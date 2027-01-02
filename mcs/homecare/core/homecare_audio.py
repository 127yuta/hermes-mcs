"""訪問中に録った会話の音声（#1421）: 受け口と区間の状態。音声は導入先の Mac の中だけに置く。

端末は録りながら1秒ずつの PCM（16 kHz・モノラル・符号付き16ビット）を送り、ここは届いた順に1つのファイルへ足す。
端末には受け取った位置だけを返し、音声そのものは返さない。録ってよいか（設定・同意・その訪問の断り・訪問の状態・
担当）は開始のときだけでなく、片を受けるたびに確かめる。片は開始した職員・端末（サインイン）からだけ受け、訪問の日付と
患者が開始のときと同じで、同じ同意の下にある間だけ足す。順番が飛んだ・送りすぎた・続けられなくなった区間は
「欠けあり」で閉じ、続きは新しい区間で録る。音声のファイルは台帳のバックアップに入らない homecare_audio/ に置き、
名前はランダムな32桁の16進で、監査・応答・エラーに名前も中身も写さない。消す処理は homecare_audio_retention が持つ。

端末は通信が切れても最大10秒分（10片）を揮発メモリに持ち、同じ片を送り直す（ここは直前の同じ片に同じ答えを返す）。
15秒（IDLE_SECONDS）届かない区間は途切れたものとして閉じる。
"""
from __future__ import annotations

import base64
import binascii
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import functools
import hashlib
import os
import re
import secrets
import sqlite3
import stat
import time

import homecare_audio_consent as consent
import homecare_files
import homecare_sessions
import homecare_settings
import homecare_visits as visits
from homecare_records import InvalidFields, require_actor
from homecare_store import Conflict, audit, transaction, in_values
from mcs_util import positive

ENABLED_KEY = "core.audio.recording_enabled"
SAMPLE_RATE = 16000
SAMPLE_BYTES = 2
_KEY = re.compile("[a-f0-9]{32}")
# One piece is at most one second: its Base64 (about 43 kB) stays inside the 64 KiB JSON body of every write.
PIECE_MAX_SAMPLES = SAMPLE_RATE
VISIT_MAX_SAMPLES = 60 * 60 * SAMPLE_RATE
# A recording that has not delivered a piece for this long has a hole: it is closed, and the rest goes in a new one.
IDLE_SECONDS = 15
# The device holds at most this many pieces (seconds) in memory while it sends one again; more is a gap.
HOLD_PIECES = 10
# A device cannot deliver more sound than time has passed since the start (plus a little for buffering).
CLOCK_SLACK_SECONDS = 10
KEEP_DAYS = 30
_PUBLIC = ("audio_id,visit_id,patient_id,state,version,next_seq,samples,has_gap,created_at,updated_at,delete_after,"
           "record_confirmed_at,deleted_at,deleted_reason,purged_at")
_PUBLIC_MEETING = ("audio_id,visit_id,meeting_id,patient_id,state,version,next_seq,samples,has_gap,created_at,"
                   "updated_at,delete_after,record_confirmed_at,deleted_at,deleted_reason,purged_at")
# Why the screen stopped: a person pressed stop, or the visit's row / the patient's screen was closed. Anything else
# (hidden, the page left, the microphone lost) is "interrupted": the segment keeps a gap even if the last piece arrived.
STOP_REASONS = ("stopped", "closed", "interrupted")
# The ledger's mark (``ledger_mark``) as the audio folder last saw it; not a sound file name, so purge never sweeps it.
_MARK = ".ledger-mark"


def recording_enabled(db):
    """Whether the office turned recording on; a missing or broken value counts as off, and so does a ledger put
    back to an earlier state (``restored``) until a person has looked at the consents and turned it on again."""
    return _switched_on(db) and not restored(db)


def _switched_on(db):
    return homecare_settings.stored_value(db, homecare_settings.CORE_SCHEMA, ENABLED_KEY) is True


def ledger_mark(db):
    """How many consent and refusal rows the ledger holds. Both tables only ever grow, so a ledger put back to an
    earlier copy (an update's rollback, a backup restored by hand) holds fewer than the audio folder last saw."""
    base = db.execute(
        "SELECT (SELECT count(*) FROM audio_consents)+(SELECT count(*) FROM visit_audio_refusals)"
    ).fetchone()[0]
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='audio_diarization_consents'"
    ).fetchone() is not None:
        base += db.execute("SELECT count(*) FROM audio_diarization_consents").fetchone()[0]
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='meeting_audio_refusals'"
    ).fetchone() is not None:
        base += db.execute("SELECT count(*) FROM meeting_audio_refusals").fetchone()[0]
    return base


def _mark_state(db):
    """The mark as the audio folder holds it: ``("none", None)`` (no folder or no mark), ``("count", n)``, or
    ``("held", since)`` when recording was stopped because the ledger went back (or the mark cannot be read). A folder
    that cannot be opened safely (a link in its place) raises OSError."""
    try:
        directory = os.open(root_for(db), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return "none", None
    try:
        fd = os.open(_MARK, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except FileNotFoundError:
        return "none", None
    finally:
        os.close(directory)
    with os.fdopen(fd, "rb") as handle:
        since = os.fstat(handle.fileno()).st_mtime
        text = handle.read(32).decode("ascii", "replace").strip()
    return ("count", int(text)) if text.isdigit() else ("held", since)


def _released(db, since):
    """A person turned recording on in the settings after it was held: they have looked at the consents."""
    row = db.execute("SELECT value_json,updated_by,updated_at FROM homecare_settings WHERE key=?",
                     (ENABLED_KEY,)).fetchone()
    return row is not None and row["value_json"] == "true" and row["updated_by"] is not None and row["updated_at"] > since


def _checked_mark(db):
    try:
        return _mark_state(db)
    except OSError:
        return "unreadable", None


def _needs_hold(db, kind, value):
    if kind in ("held", "unreadable"):
        return True
    mark = ledger_mark(db)
    return mark > 0 if kind == "none" else value > mark


def restored(db):
    """Whether recording, listening and summaries stop because this ledger may have gone back to an earlier state.
    Read only. True while the folder keeps a held mark (until ``release`` writes the count back after a person turned
    recording on), when consents or refusals exist but the folder has no mark (the ledger was put on another Mac, or
    the folder went away), when the folder's count is above the ledger's, and when the folder cannot be read safely
    (a link in its place). The text kept stays readable."""
    return _needs_hold(db, *_checked_mark(db))


def hold(db, registry, *, reason):
    """Stop recording because the ledger went back: the folder keeps a held mark until a person turns recording on
    again, and inside a transaction the setting is turned off as the system. A mark already held is left as it is,
    so the time it was held stays. Return whether the hold is recorded outside the ledger. Without ``registry``
    (a start, which is refused and rolled back anyway) only the mark is written."""
    if db.in_transaction and registry is not None:
        disable_tx(db, registry, reason=reason)
    return hold_mark(db)


def hold_mark(db):
    """Hold playback and recording in the audio folder, also when the ledger was prepared separately."""
    try:
        if _mark_state(db)[0] == "held":
            return True
        directory = open_root(db, create=True)
    except OSError:
        return False
    return _write_mark(directory, "restored")


def check_tx(db, registry, *, require_hold=False):
    """Before a consent, a refusal or a start is written in this transaction, and in the periodic purge: a ledger that
    went back is held first, so the row about to be added cannot make the counts look even again. Whether it was."""
    kind, since = _checked_mark(db)
    if not _needs_hold(db, kind, since):
        return False
    if kind == "held" and _released(db, since):
        return True  # Keep the administrator's decision until the count can be written.
    saved = hold(db, registry, reason="台帳が前の状態に戻ったため。同意の記録を確かめてから有効にしてください")
    if require_hold and not saved:
        raise OSError("storage_unavailable")
    return True


def _write_mark(directory, text):
    """Replace the mark in one step; whether it was replaced. A failure leaves the mark that was there."""
    temporary = f"{_MARK}.{secrets.token_hex(8)}"
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
        with os.fdopen(fd, "wb") as handle:
            handle.write(text.encode("ascii"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, _MARK, src_dir_fd=directory, dst_dir_fd=directory)
        return True
    except OSError:
        try:
            os.unlink(temporary, dir_fd=directory)
        except OSError:
            pass
        return False
    finally:
        os.close(directory)


@contextmanager
def consent_change(db, registry):
    """A consent or refusal must never conceal a put-back by bringing the count up to the old mark."""
    with transaction(db):
        held = check_tx(db, registry, require_hold=True)
        first = not held and ledger_mark(db) == 0
        yield
        # Seed with the committed count before unlocking. A rollback leaves a valid zero, and a concurrent
        # purge after commit sees a count, not a missing mark. Only the first write may initialize it.
        if first and _mark_state(db)[0] == "none" and not _write_mark(open_root(db, create=True), "0"):
            raise OSError("storage_unavailable")
    save_mark(db)


def save_mark(db):
    """Write the ledger's count into the audio folder, after the transaction that changed it closed. Counted and
    written under the write lock, so two writers never put an older count over a newer one. A held mark, or a count
    above the ledger's, is left for the hold. A missing mark is never recreated here."""
    try:
        with transaction(db):
            kind, value = _mark_state(db)
            mark = ledger_mark(db)
            if kind != "count" or value >= mark:
                return
            directory = open_root(db)
            _write_mark(directory, str(mark))
    except (OSError, sqlite3.Error):
        return


def release(db):
    """After a person turned recording on, having looked at the consents: the held mark becomes this ledger's count
    again, so turning recording off later does not stop listening. Done under the write lock, reading the ledger and
    the mark again there, so no other write is in between. Asked right after the settings were saved and by the
    periodic purge. When the mark cannot be written it stays held (recording, listening and summaries stay stopped)
    and the next purge tries again. Whether it was released."""
    with transaction(db):
        try:
            kind, since = _mark_state(db)
        except OSError:
            return False
        if kind != "held" or not _released(db, since):
            return False
        try:
            directory = open_root(db)
        except OSError:
            return False
        return _write_mark(directory, str(ledger_mark(db)))


def disable_tx(db, registry, *, reason):
    """Turn recording off as the system (a ledger put back). A person turns it on again in the settings after looking
    at the consents. Audited as a settings change by the declared system actor; nothing is written when already off."""
    if not db.in_transaction:
        raise RuntimeError("audio write outside transaction")
    row = db.execute("SELECT setting_id,value_json FROM homecare_settings WHERE key=?", (ENABLED_KEY,)).fetchone()
    if row is None or row["value_json"] == "false":
        return False
    now = time.time()
    db.execute("UPDATE homecare_settings SET value_json='false',version=version+1,updated_by=NULL,updated_at=? "
               "WHERE setting_id=?", (now, row["setting_id"]))
    from homecare_store import system_audit
    system_audit(db, registry, "core.audio_retention", "settings.update", row["setting_id"],
                 {"key": ENABLED_KEY, "value": row["value_json"] == "true"},
                 {"key": ENABLED_KEY, "value": False, "reason": reason})
    return True


def root_for(db):
    """The audio directory beside the database; a sibling of homecare_files, which the backups never walk into."""
    return homecare_files.root_for(db).parent / "homecare_audio"


def open_root(db, *, create=False):
    """A descriptor of the audio directory; a link in its place is refused, never followed."""
    root = root_for(db)
    if create:
        root.mkdir(mode=0o700, exist_ok=True)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if stat.S_IMODE(os.fstat(fd).st_mode) != 0o700:
            os.fchmod(fd, 0o700)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _has_meeting_column(db):
    return any(col["name"] == "meeting_id" for col in db.execute("PRAGMA table_info(visit_audio)"))


def _public_columns(db):
    return _PUBLIC_MEETING if _has_meeting_column(db) else _PUBLIC


def public(row):
    """A segment as the screen sees it: no file name, no content."""
    keys = row.keys() if hasattr(row, "keys") else ()
    cols = _PUBLIC_MEETING.split(",") if "meeting_id" in keys else _PUBLIC.split(",")
    out = {key: row[key] for key in cols}
    out["seconds"] = row["samples"] // SAMPLE_RATE
    out["has_gap"] = bool(row["has_gap"])
    return out


def _row(db, visit_id, audio_id):
    cols = _public_columns(db)
    row = db.execute(f"SELECT {cols},actor,consent_id,storage_key,last_digest,visit_date,session_tag FROM visit_audio "
                     "WHERE audio_id=? AND visit_id=?", (audio_id, visit_id)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return row


def _meeting_row(db, meeting_id, audio_id):
    row = db.execute(
        f"SELECT {_PUBLIC_MEETING},actor,consent_id,storage_key,last_digest,visit_date,session_tag FROM visit_audio "
        "WHERE audio_id=? AND meeting_id=?",
        (audio_id, meeting_id),
    ).fetchone()
    if row is None:
        raise ValueError("not_found")
    return row


def _visit(db, visit_id):
    if not positive(visit_id):
        raise InvalidFields(["visit"])
    row = db.execute("SELECT visit_id,patient_id,staff_id,status,visit_date,version FROM visits WHERE visit_id=?",
                     (visit_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return row


def _meeting(db, meeting_id):
    if not positive(meeting_id):
        raise InvalidFields(["meeting"])
    row = db.execute(
        "SELECT m.meeting_id,m.patient_id,m.kind,m.meeting_date,m.start_time,m.end_time,m.version,"
        "p.name AS patient_name "
        "FROM patient_meetings m JOIN patients p ON p.patient_id=m.patient_id "
        "WHERE m.meeting_id=?",
        (meeting_id,),
    ).fetchone()
    if row is None:
        raise ValueError("not_found")
    return row


def _meeting_attendees(db, meeting_id):
    return [
        row["staff_id"]
        for row in db.execute(
            "SELECT staff_id FROM patient_meeting_staff WHERE meeting_id=? ORDER BY staff_id",
            (meeting_id,),
        )
    ]


def refused_visits(db, visit_ids):
    """The visits among ``visit_ids`` for which recording was refused."""
    ids = sorted({value for value in visit_ids if positive(value)})
    if not ids:
        return set()
    marks, params = in_values(ids)
    return {row[0] for row in db.execute(
        f"SELECT visit_id FROM visit_audio_refusals WHERE visit_id IN ({marks})", params)}


def refused_meetings(db, meeting_ids):
    """The meetings among ``meeting_ids`` for which recording was refused."""
    ids = sorted({value for value in meeting_ids if positive(value)})
    if not ids or db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='meeting_audio_refusals'"
    ).fetchone() is None:
        return set()
    marks, params = in_values(ids)
    return {row[0] for row in db.execute(
        f"SELECT meeting_id FROM meeting_audio_refusals WHERE meeting_id IN ({marks})", params)}


def refused(db, visit_id):
    return bool(refused_visits(db, [visit_id]))


def meeting_refused(db, meeting_id):
    return bool(refused_meetings(db, [meeting_id]))


def blocker(db, visit, *, starting, today=None, transcription_ready=None):
    """Why this visit may not be recorded now, as a fixed code, or None. Checked on every piece, not only at the start."""
    if not recording_enabled(db):
        return "disabled"
    if consent.recording_consent(db, visit["patient_id"]) is None:
        return "no_consent"
    if refused(db, visit["visit_id"]):
        return "refused"
    if visit["status"] != "planned":
        return "visit_closed"
    if starting and visit["visit_date"] != (today or visits.site_today()):
        return "not_today"
    if starting:
        ready = (_transcription_ready(db, visit["patient_id"])
                 if transcription_ready is None else bool(transcription_ready))
        if not ready:
            return "transcription_not_ready"
    return None


def _transcription_ready(db, patient_id, *, meeting=False):
    """A recording is started only when what it is for can follow: the sound is turned into text on this Mac."""
    import homecare_transcription  # it reads this module's rows; imported here to keep the two apart
    return homecare_transcription.ready(db, meeting=meeting, patient_id=patient_id)


def meeting_blocker(db, meeting, *, starting, today=None, transcription_ready=None):
    """Why this meeting may not be recorded now, as a fixed code, or None. Checked on every piece, not only at start."""
    if not recording_enabled(db):
        return "disabled"
    if consent.recording_consent(db, meeting["patient_id"]) is None:
        return "no_consent"
    if meeting_refused(db, meeting["meeting_id"]):
        return "refused"
    if starting and meeting["meeting_date"] != (today or visits.site_today()):
        return "not_today"
    if starting:
        ready = (_transcription_ready(db, meeting["patient_id"], meeting=True)
                 if transcription_ready is None else bool(transcription_ready))
        if not ready:
            return "transcription_not_ready"
    return None


def assignment_blocker(visit, staff_id):
    """Only the staff member the visit is assigned to records it; no one records a visit without one."""
    if visit["staff_id"] is None:
        return "unassigned"
    if visit["staff_id"] != staff_id:
        return "not_assigned"
    return None


def meeting_assignment_blocker(attendee_ids, staff_id):
    """Only a staff member attending the meeting records it; no one records a meeting without attendees."""
    if not attendee_ids:
        return "unassigned"
    if staff_id not in attendee_ids:
        return "not_assigned"
    return None


def _visit_samples(db, visit_id):
    return db.execute("SELECT coalesce(sum(samples),0) FROM visit_audio WHERE visit_id=? AND state<>'deleted'",
                      (visit_id,)).fetchone()[0]


def start_refusal(db, visit_id, session_tag, *, now=None):
    """Why another segment cannot be opened for the visit right now, as the Conflict code, or None. ``now`` is for a
    reader that has not run ``close_idle``: a recording it would close is not counted."""
    live, args = ("", ()) if now is None else (" AND updated_at>=?", (now - IDLE_SECONDS,))
    if db.execute(f"SELECT 1 FROM visit_audio WHERE visit_id=? AND state='recording'{live}",
                  (visit_id, *args)).fetchone():
        return "audio_not_allowed"  # another device is recording this visit right now
    # One sign-in (one device) records one visit or meeting at a time. The other recording is never cut here:
    # it ends when it is stopped, or after IDLE_SECONDS without a piece (close_idle).
    if db.execute(
        "SELECT 1 FROM visit_audio WHERE session_tag=? AND state='recording' "
        f"AND (visit_id IS NULL OR visit_id<>?){live}",
        (session_tag, visit_id, *args),
    ).fetchone():
        return "audio_busy"
    if _visit_samples(db, visit_id) >= VISIT_MAX_SAMPLES:
        return "audio_too_long"
    return None


def _meeting_samples(db, meeting_id):
    return db.execute("SELECT coalesce(sum(samples),0) FROM visit_audio WHERE meeting_id=? AND state<>'deleted'",
                      (meeting_id,)).fetchone()[0]


def _live(row, now, *, received_at=None):
    """Measure the idle gap at receipt, before model checks. The retention deadline still applies at write time."""
    gap_at = now if received_at is None else received_at
    return row["state"] == "recording" and gap_at - row["updated_at"] <= IDLE_SECONDS and row["delete_after"] > now


def _project_segments(rows, now):
    segments = []
    for row in rows:
        item = public(row)
        if item["state"] != "deleted" and row["delete_after"] <= now:
            # The keeping period ended and the periodic deletion has not run yet: it is gone for every reader.
            item.update(state="deleted", deleted_reason="expired", deleted_at=row["delete_after"])
        elif item["state"] == "recording" and not _live(row, now):
            item.update(state="interrupted", has_gap=True)
        segments.append(item)
    live = next((item for item in segments if item["state"] == "recording"), None)
    return segments, live


def status(db, visit_id, *, actor_context=None, now=None):
    """What the visit screen needs: may this visit be recorded (``blocked``), may the caller record it
    (``caller_blocked``), the live segment, and every segment's state. A start is offered only when both allow it."""
    now = time.time() if now is None else now
    visit = _visit(db, visit_id)
    cols = _public_columns(db)
    rows = db.execute(f"SELECT {cols} FROM visit_audio WHERE visit_id=? ORDER BY audio_id", (visit_id,)).fetchall()
    segments, live = _project_segments(rows, now)
    reason = blocker(db, visit, starting=True)
    if reason is None and _visit_samples(db, visit_id) >= VISIT_MAX_SAMPLES:
        reason = "too_long"
    caller = caller_blocker(db, actor_context, now=now) or assignment_blocker(visit, (actor_context or {}).get("staff_id"))
    holder = consent.recording_consent(db, visit["patient_id"])
    return {"visit_id": visit_id, "patient_id": visit["patient_id"], "visit_version": visit["version"],
            "recording_enabled": recording_enabled(db), "restored": restored(db),
            "consent_agreed": holder is not None, "consent_id": holder["consent_id"] if holder else None,
            "blocked": reason, "caller_blocked": caller, "can_start": reason is None and caller is None and live is None,
            "live": live, "segments": segments, "piece_max_samples": PIECE_MAX_SAMPLES, "sample_rate": SAMPLE_RATE,
            "idle_seconds": IDLE_SECONDS, "hold_pieces": HOLD_PIECES}


def meeting_status(db, meeting_id, *, actor=None, actor_context=None, now=None, transcription_ready=None):
    """What the meeting screen needs: may this meeting be recorded (``blocked``), may the caller record it
    (``caller_blocked``), the live segment, and every segment's state."""
    now = time.time() if now is None else now
    meeting = _meeting(db, meeting_id)
    attendee_ids = _meeting_attendees(db, meeting_id)
    rows = db.execute(
        f"SELECT {_PUBLIC_MEETING} FROM visit_audio WHERE meeting_id=? ORDER BY audio_id",
        (meeting_id,),
    ).fetchall()
    segments, live = _project_segments(rows, now)
    reason = meeting_blocker(db, meeting, starting=True, transcription_ready=transcription_ready)
    if reason is None and _meeting_samples(db, meeting_id) >= VISIT_MAX_SAMPLES:
        reason = "too_long"
    staff_id = (actor_context or {}).get("staff_id")
    if staff_id is None and actor is not None:
        staff_id = actor
    caller = caller_blocker(db, actor_context, now=now) or meeting_assignment_blocker(attendee_ids, staff_id)
    holder = consent.recording_consent(db, meeting["patient_id"])
    return {
        "meeting_id": meeting_id,
        "meeting_date": meeting["meeting_date"],
        "start_time": meeting["start_time"],
        "end_time": meeting["end_time"],
        "meeting_kind": meeting["kind"],
        "patient_id": meeting["patient_id"],
        "patient_name": meeting["patient_name"],
        "meeting_version": meeting["version"],
        "attendee_ids": attendee_ids,
        "recording_enabled": recording_enabled(db),
        "restored": restored(db),
        "consent_agreed": holder is not None,
        "consent_id": holder["consent_id"] if holder else None,
        "blocked": reason,
        "caller_blocked": caller,
        "can_start": reason is None and caller is None and live is None,
        "live": live,
        "segments": segments,
        "piece_max_samples": PIECE_MAX_SAMPLES,
        "sample_rate": SAMPLE_RATE,
        "idle_seconds": IDLE_SECONDS,
        "hold_pieces": HOLD_PIECES,
    }


class _PrepareClose(Exception):
    """録音終了を伴う台帳操作を、書込みロックを離してから照合する。"""


@dataclass
class _CloseProbe:
    db: sqlite3.Connection
    prepared: bool = False
    refusal: str | None = None


_CLOSE_PROBE = ContextVar("audio_close_probe", default=None)


def prepare_implicit_close(write):
    """訪問の完了や片の拒否で実際に録音が終わるときだけ、取引の外で事前照合する。"""
    @functools.wraps(write)
    def run(db, *args, **kwargs):
        if db.in_transaction:
            # 巡回や候補採用など、複数の操作をまとめる最外の呼出しに戻す。
            return write(db, *args, **kwargs)
        probe = _CloseProbe(db)
        token = _CLOSE_PROBE.set(probe)
        try:
            try:
                return write(db, *args, **kwargs)
            except _PrepareClose:
                # ここまでの変更は台帳だけで、取引全体がロールバック済み。片の追記前に限る。
                import homecare_audio_pipeline
                with homecare_audio_pipeline.prepare_intake(db):
                    # 範囲・権限・版・同意・片の順序をすべて再判定する。再実行は一度だけ。
                    probe.prepared = True
                    return write(db, *args, **kwargs)
        finally:
            _CLOSE_PROBE.reset(token)
    return run


def _close(db, where, args, *, whole, now, implicit=False):
    """The one way a recording segment ends: sealed when whole, otherwise interrupted with a gap. Its text is queued.
    The ids of the segments closed."""
    from homecare_transcription import enqueue

    rows = db.execute(
        "UPDATE visit_audio SET state=?,has_gap=max(has_gap,?),version=version+1,updated_at=? "
        f"WHERE state='recording' AND {where} RETURNING audio_id,storage_key,samples",
        ("sealed" if whole else "interrupted", 0 if whole else 1, now, *args)).fetchall()
    ids = [row["audio_id"] for row in rows]
    probe = _CLOSE_PROBE.get()
    if ids and implicit and probe is not None and probe.db is db and not probe.prepared:
        raise _PrepareClose
    for row in rows:
        # 片の追記後に台帳の確定が失敗した余りを、再生と文字起こしの前に切る。
        try:
            trim_tail(db, row)
        except OSError:
            pass  # 停止は妨げない。定期の処理がもう一度切る
        enqueue(db, row["audio_id"])
    return ids


def close_idle(db, visit_id, now):
    """A recording left silent (a lost connection, a restart) is closed with a hole before anything new starts."""
    _close(db, "(? IS NULL OR visit_id=?) AND updated_at<?", (visit_id, visit_id, now - IDLE_SECONDS),
           whole=False, now=now)


def close_for_visit_tx(db, visit_id, *, now=None):
    """The visit was marked done or cancelled: its recording ends here, with a gap, in the same transaction. The
    sound is kept for its period; undoing a cancellation never continues the same segment."""
    if not db.in_transaction:
        raise RuntimeError("audio write outside transaction")
    return _close(db, "visit_id=?", (visit_id,), whole=False, now=time.time() if now is None else now, implicit=True)


def playable(db, row, *, now=None):
    """May this segment's sound still be read? Only while it is kept (not deleted, not past its keeping period),
    finished, the visit or meeting is not refused, and the patient's consent is still the one it was recorded under.
    The screen is told only yes or no; why the sound is gone (withdrawal, refusal, expiry) is not said."""
    now = time.time() if now is None else now
    if row["state"] not in ("sealed", "interrupted") or row["deleted_at"] is not None or row["purged_at"] is not None:
        return False
    if row["delete_after"] <= now or row["samples"] <= 0:
        return False
    visit_id = row["visit_id"]
    meeting_id = row["meeting_id"] if "meeting_id" in row.keys() else None
    if visit_id is not None and refused(db, visit_id):
        return False
    if meeting_id is not None and meeting_refused(db, meeting_id):
        return False
    if restored(db):
        return False  # an older ledger's consent is not trusted until a person has looked at the consents
    holder = consent.recording_consent(db, row["patient_id"])
    return holder is not None and holder["consent_id"] == row["consent_id"]


def _open_private(db, key, flags, error):
    """Open one sound file by its name: only 32 hexadecimal digits, never through a link, and only a regular file
    with one name, owned by this user and readable by no one else. Anything else is ``error``, never other content."""
    if not isinstance(key, str) or not _KEY.fullmatch(key):
        raise ValueError(error)
    try:
        directory = open_root(db)
    except FileNotFoundError:
        raise ValueError(error) from None
    try:
        try:
            fd = os.open(key, flags | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        except (FileNotFoundError, NotADirectoryError):
            raise ValueError(error) from None
    finally:
        os.close(directory)
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600):
        os.close(fd)
        raise ValueError(error)
    return fd, info


def trim_tail(db, row):
    """Cut a tail no piece was counted for (a write cut short before its transaction rolled back), so the file
    holds exactly the samples the ledger confirmed. Only a file the intake itself would write to (its name, not a
    link, one name, this user's, 0600) is touched; anything else is left as it is."""
    try:
        fd, info = _open_private(db, row["storage_key"], os.O_WRONLY, "file_missing")
    except ValueError:
        return
    try:
        size = row["samples"] * SAMPLE_BYTES
        if info.st_size > size:
            os.ftruncate(fd, size)
            os.fsync(fd)
    finally:
        os.close(fd)


def read_samples(db, row, start, count):
    """``count`` samples of the segment's file from ``start``, read only from the private file whose size matches the
    ledger. A missing or changed file reads as not found, never as other content."""
    if not (0 <= start and 0 < count and start + count <= row["samples"]):
        raise ValueError("not_found")
    fd, info = _open_private(db, row["storage_key"], os.O_RDONLY, "not_found")
    try:
        if info.st_size != row["samples"] * SAMPLE_BYTES:
            raise ValueError("not_found")
        data = os.pread(fd, count * SAMPLE_BYTES, start * SAMPLE_BYTES)
    finally:
        os.close(fd)
    if len(data) != count * SAMPLE_BYTES:
        raise ValueError("not_found")
    return data


def caller_blocker(db, actor_context, *, now=None):
    """Why the caller may not record, or None. Recording runs only for a signed-in, active staff member: a launch
    without a sign-in never opens a microphone. The screen asks this before it asks for the microphone."""
    context = actor_context or {}
    if context.get("auth_method") != "session":
        return "auth_required"
    try:
        require_actor(db, context.get("staff_id"))
    except ValueError as error:
        return str(error)
    session_id = context.get("session_id")
    if session_id is not None and not homecare_sessions.live(db, session_id, context.get("staff_id"), now):
        return "auth_required"  # 失効・取消・無操作で切れたサインインは、取引の中でも通さない
    return None


def _require_session(db, actor_context, actor, *, now=None):
    """The writer is the signed-in staff member itself (the body's actor cannot stand in for the session); the
    tag of that sign-in, which ties a segment to the device that started it."""
    reason = caller_blocker(db, actor_context, now=now)
    if reason is not None:
        raise ValueError(reason)
    tag = actor_context.get("session_tag")
    if actor_context.get("staff_id") != actor or not isinstance(tag, str) or not _KEY.fullmatch(tag):
        raise ValueError("auth_required")
    return tag


def _floor(db):
    floor = homecare_settings.stored_value(db, homecare_settings.CORE_SCHEMA, "core.security.upload_free_floor_mb")
    if floor is None:
        raise ValueError("upload_floor_invalid")
    return floor


def _allocate_audio_file(db):
    """Verify disk floor and create one empty 0600 private file in homecare_audio/, returning its 32-hex key."""
    floor = _floor(db)
    key = secrets.token_hex(16)
    fd = open_root(db, create=True)
    try:
        if not homecare_files.enough_free(root_for(db), PIECE_MAX_SAMPLES * SAMPLE_BYTES, floor_mb=floor):
            raise ValueError("disk_full")
        os.close(os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd))
    finally:
        os.close(fd)
    return key


def start_tx(db, visit_id, *, actor, actor_context, expected_version, consent_id, now=None):
    """Open a new segment for the visit; the empty file is made inside the caller's write transaction.

    ``expected_version`` is the visit the screen shows and ``consent_id`` the consent it shows: a visit or a consent
    changed since (another device, a revocation) is refused, so the screen reads again before a microphone stays open."""
    if not db.in_transaction:
        raise RuntimeError("audio write outside transaction")
    now = time.time() if now is None else now
    require_actor(db, actor)
    tag = _require_session(db, actor_context, actor, now=now)
    visit = _visit(db, visit_id)
    check_tx(db, None)
    reason = blocker(db, visit, starting=True)
    if reason == "disabled":
        raise ValueError("module_disabled")
    if reason is not None or assignment_blocker(visit, actor) is not None:
        raise Conflict("audio_not_allowed")
    holder = consent.recording_consent(db, visit["patient_id"])
    if (type(expected_version) is not int or expected_version != visit["version"]
            or type(consent_id) is not int or consent_id != holder["consent_id"]):
        raise Conflict("version_conflict")
    close_idle(db, None, now)
    limit = start_refusal(db, visit_id, tag)
    if limit is not None:
        raise Conflict(limit)
    key = _allocate_audio_file(db)
    audio_id = db.execute(
        "INSERT INTO visit_audio(visit_id,patient_id,consent_id,actor,visit_date,session_tag,state,storage_key,"
        "created_at,updated_at,delete_after) VALUES(?,?,?,?,?,?,'recording',?,?,?,?)",
        (visit_id, visit["patient_id"], holder["consent_id"], actor, visit["visit_date"], tag, key, now, now,
         now + KEEP_DAYS * 86400)).lastrowid
    audit(db, actor, "audio.start", audio_id, None, {"visit_id": visit_id, "consent_id": holder["consent_id"]})
    return public(_row(db, visit_id, audio_id))


def start_meeting_tx(db, registry, meeting_id, expected_meeting_version, consent_id, *,
                     actor, actor_context=None, now=None, transcription_ready=None):
    """Open a new segment for the conference/meeting inside the caller's write transaction."""
    if not db.in_transaction:
        raise RuntimeError("audio write outside transaction")
    now = time.time() if now is None else now
    require_actor(db, actor)
    tag = _require_session(db, actor_context, actor, now=now)
    meeting = _meeting(db, meeting_id)
    attendee_ids = _meeting_attendees(db, meeting_id)
    check_tx(db, None)
    reason = meeting_blocker(db, meeting, starting=True, transcription_ready=transcription_ready)
    if reason == "disabled":
        raise ValueError("module_disabled")
    if reason is not None or meeting_assignment_blocker(attendee_ids, actor) is not None:
        raise Conflict("audio_not_allowed")
    holder = consent.recording_consent(db, meeting["patient_id"])
    if (type(expected_meeting_version) is not int or expected_meeting_version != meeting["version"]
            or type(consent_id) is not int or consent_id != holder["consent_id"]):
        raise Conflict("version_conflict")
    close_idle(db, None, now)
    if db.execute("SELECT 1 FROM visit_audio WHERE meeting_id=? AND state='recording'", (meeting_id,)).fetchone():
        raise Conflict("audio_not_allowed")
    if db.execute(
        "SELECT 1 FROM visit_audio WHERE session_tag=? AND state='recording' "
        "AND (meeting_id IS NULL OR meeting_id<>?)",
        (tag, meeting_id),
    ).fetchone():
        raise Conflict("audio_busy")
    if _meeting_samples(db, meeting_id) >= VISIT_MAX_SAMPLES:
        raise Conflict("audio_too_long")
    key = _allocate_audio_file(db)
    audio_id = db.execute(
        "INSERT INTO visit_audio(visit_id,meeting_id,patient_id,consent_id,actor,visit_date,session_tag,state,"
        "storage_key,created_at,updated_at,delete_after) VALUES(NULL,?,?,?,?,?,?,'recording',?,?,?,?)",
        (meeting_id, meeting["patient_id"], holder["consent_id"], actor, meeting["meeting_date"], tag, key, now, now,
         now + KEEP_DAYS * 86400),
    ).lastrowid
    audit(db, actor, "audio.start", audio_id, None, {"meeting_id": meeting_id, "consent_id": holder["consent_id"]})
    return public(_meeting_row(db, meeting_id, audio_id))


def _decode(pcm):
    if not isinstance(pcm, str) or not pcm:
        raise InvalidFields(["pcm"])
    if len(pcm) > (PIECE_MAX_SAMPLES * SAMPLE_BYTES + 2) // 3 * 4:
        raise ValueError("payload_too_large")
    try:
        data = base64.b64decode(pcm, validate=True)
    except (binascii.Error, ValueError):
        raise InvalidFields(["pcm"]) from None
    if not data or len(data) % SAMPLE_BYTES or len(data) > PIECE_MAX_SAMPLES * SAMPLE_BYTES:
        raise InvalidFields(["pcm"])
    return data


def _append(db, key, offset, data):
    """Add ``data`` at ``offset``: a tail written by a failed earlier attempt is cut first, so it is never read."""
    out, found = _open_private(db, key, os.O_WRONLY, "file_missing")
    try:
        if found.st_size < offset:
            raise ValueError("file_missing")
        os.ftruncate(out, offset)
        written = os.pwrite(out, data, offset)
        if written != len(data):
            raise OSError("short write")
        os.fsync(out)
    finally:
        os.close(out)


def _piece_refusal(db, visit, row, seq, samples, now):
    """Why this piece ends its segment, as the Conflict code the screen gets, or None. Checked after the sender is
    known to be the one that started it, so nobody else can end another person's recording."""
    holder = consent.recording_consent(db, visit["patient_id"])
    if (blocker(db, visit, starting=False) is not None or holder is None or holder["consent_id"] != row["consent_id"]
            or visit["staff_id"] != row["actor"] or visit["visit_date"] != row["visit_date"]):
        return "audio_not_allowed"
    if not _live(row, now) or seq != row["next_seq"]:
        return "audio_out_of_order"
    if _visit_samples(db, visit["visit_id"]) + samples > VISIT_MAX_SAMPLES:
        return "audio_too_long"
    if row["samples"] + samples > (now - row["created_at"] + CLOCK_SLACK_SECONDS) * SAMPLE_RATE:
        return "audio_out_of_order"  # more sound than time has passed
    return None


def _meeting_piece_refusal(db, meeting, attendee_ids, row, seq, samples, now):
    """Why this meeting piece ends its segment, as the Conflict code, or None."""
    holder = consent.recording_consent(db, meeting["patient_id"])
    if (meeting_blocker(db, meeting, starting=False, transcription_ready=True) is not None
            or holder is None or holder["consent_id"] != row["consent_id"]
            or row["actor"] not in attendee_ids or meeting["meeting_date"] != row["visit_date"]):
        return "audio_not_allowed"
    if not _live(row, now) or seq != row["next_seq"]:
        return "audio_out_of_order"
    if _meeting_samples(db, meeting["meeting_id"]) + samples > VISIT_MAX_SAMPLES:
        return "audio_too_long"
    if row["samples"] + samples > (now - row["created_at"] + CLOCK_SLACK_SECONDS) * SAMPLE_RATE:
        return "audio_out_of_order"
    return None


def _commit_piece_tx(db, row, audio_id, seq, data, refusal, audit_context, *, actor, now):
    """Shared piece commit/refusal handling for both visit and meeting segments."""
    digest = hashlib.sha256(data).hexdigest()
    if row["state"] == "recording" and seq == row["next_seq"] - 1 and digest == row["last_digest"]:
        return {"audio_id": audio_id, "next_seq": row["next_seq"], "seconds": row["samples"] // SAMPLE_RATE}
    samples = len(data) // SAMPLE_BYTES
    if row["state"] != "recording":
        raise Conflict(refusal or "audio_out_of_order")  # already closed (or deleted): nothing more to close
    probe = _CLOSE_PROBE.get()
    if probe is not None and probe.db is db:
        # 照合中に時間が進んだり先行の片が届いたりしても、一度拒んだ片は追記しない。
        probe.refusal = refusal = refusal or probe.refusal
    if refusal is not None:
        _close(db, "audio_id=?", (audio_id,), whole=False, now=now, implicit=True)
        audit(db, actor, "audio.stop", audio_id, None, {
            **audit_context, "state": "interrupted", "samples": row["samples"], "has_gap": True, "reason": refusal,
        })
        return {"closed": refusal}
    if not homecare_files.enough_free(root_for(db), len(data), floor_mb=_floor(db)):
        raise ValueError("disk_full")
    _append(db, row["storage_key"], row["samples"] * SAMPLE_BYTES, data)
    db.execute("UPDATE visit_audio SET samples=samples+?,next_seq=next_seq+1,last_digest=?,updated_at=? "
               "WHERE audio_id=?", (samples, digest, now, audio_id))
    return {"audio_id": audio_id, "next_seq": row["next_seq"] + 1, "seconds": (row["samples"] + samples) // SAMPLE_RATE}


def piece_tx(db, visit_id, audio_id, seq, pcm, *, actor, actor_context, now=None):
    """Add one piece in order. The same last piece sent again gets the same answer.

    A piece that may not be added (a skipped number, too much sound, a visit or consent that changed) closes the
    segment with a gap and answers ``{"closed": <Conflict code>}``: the caller commits the close, then refuses."""
    if not db.in_transaction:
        raise RuntimeError("audio write outside transaction")
    now = time.time() if now is None else now
    require_actor(db, actor)
    tag = _require_session(db, actor_context, actor, now=now)
    if type(seq) is not int or seq < 0:
        raise InvalidFields(["seq"])
    data = _decode(pcm)
    visit = _visit(db, visit_id)
    row = _row(db, visit_id, audio_id)
    if row["actor"] != actor or row["session_tag"] != tag or row["patient_id"] != visit["patient_id"]:
        raise Conflict("audio_not_allowed")
    samples = len(data) // SAMPLE_BYTES
    refusal = _piece_refusal(db, visit, row, seq, samples, now)
    return _commit_piece_tx(db, row, audio_id, seq, data, refusal, {"visit_id": visit_id}, actor=actor, now=now)


def piece_meeting_tx(db, meeting_id, audio_id, seq, pcm_b64, *, actor, actor_context=None, now=None):
    """Add one PCM piece in order to a conference/meeting recording segment."""
    if not db.in_transaction:
        raise RuntimeError("audio write outside transaction")
    now = time.time() if now is None else now
    require_actor(db, actor)
    tag = _require_session(db, actor_context, actor, now=now)
    if type(seq) is not int or seq < 0:
        raise InvalidFields(["seq"])
    data = _decode(pcm_b64)
    meeting = _meeting(db, meeting_id)
    row = _meeting_row(db, meeting_id, audio_id)
    if row["actor"] != actor or row["session_tag"] != tag or row["patient_id"] != meeting["patient_id"]:
        raise Conflict("audio_not_allowed")
    attendee_ids = _meeting_attendees(db, meeting_id)
    samples = len(data) // SAMPLE_BYTES
    refusal = _meeting_piece_refusal(db, meeting, attendee_ids, row, seq, samples, now)
    return _commit_piece_tx(db, row, audio_id, seq, data, refusal, {"meeting_id": meeting_id}, actor=actor, now=now)


def _started_here(row, actor, actor_context):
    """この区間を始めた職員の、同じサインインからの停止か。確かめられない停止（``actor_context`` 無し）は違うとみなす。"""
    context = actor_context or {}
    return (row["actor"] == actor and context.get("auth_method") == "session" and context.get("staff_id") == actor
            and context.get("session_tag") == row["session_tag"])


def _stop_segment_tx(db, row, audio_id, last_seq, *, actor, actor_context, reason, audit_context, now, received_at):
    if row["state"] == "recording":
        # 別の職員・端末の停止も受け付けるが、始めた端末の残りの片が届かなくなるので欠けを残す。
        whole = (_started_here(row, actor, actor_context) and reason != "interrupted"
                 and last_seq == row["next_seq"] - 1 and _live(row, now, received_at=received_at))
        _close(db, "audio_id=?", (audio_id,), whole=whole, now=now)
        audit(db, actor, "audio.stop", audio_id, None, {
            **audit_context, "state": "sealed" if whole else "interrupted",
            "samples": row["samples"], "has_gap": not whole, "reason": reason,
        })


def stop_tx(db, visit_id, audio_id, last_seq, *, actor, actor_context=None, reason, now=None, received_at=None):
    """Close a segment. It is whole only when the sign-in that started it stopped it or closed its screen (``reason``)
    and the device's last piece is the last one received; anything else keeps a gap. Stopping is always allowed."""
    if not db.in_transaction:
        raise RuntimeError("audio write outside transaction")
    now = time.time() if now is None else now
    require_actor(db, actor)
    if type(last_seq) is not int or last_seq < -1:
        raise InvalidFields(["last_seq"])
    if reason not in STOP_REASONS:
        raise InvalidFields(["reason"])
    row = _row(db, visit_id, audio_id)
    _stop_segment_tx(db, row, audio_id, last_seq, actor=actor, actor_context=actor_context, reason=reason,
                     audit_context={"visit_id": visit_id}, now=now, received_at=received_at)
    return public(_row(db, visit_id, audio_id))


def stop_meeting_tx(db, meeting_id, audio_id, last_seq, *, actor, actor_context=None, reason="stopped", now=None,
                    received_at=None):
    """Close a conference/meeting recording segment cleanly."""
    if not db.in_transaction:
        raise RuntimeError("audio write outside transaction")
    now = time.time() if now is None else now
    require_actor(db, actor)
    if actor_context is not None and actor_context.get("staff_id") is not None and actor_context.get("staff_id") != actor:
        raise ValueError("actor_required")
    if type(last_seq) is not int or last_seq < -1:
        raise InvalidFields(["last_seq"])
    if reason not in STOP_REASONS:
        raise InvalidFields(["reason"])
    row = _meeting_row(db, meeting_id, audio_id)
    _stop_segment_tx(db, row, audio_id, last_seq, actor=actor, actor_context=actor_context, reason=reason,
                     audit_context={"meeting_id": meeting_id}, now=now, received_at=received_at)
    return public(_meeting_row(db, meeting_id, audio_id))


def refuse_tx(db, visit_id, *, actor):
    """Record that this visit is not recorded; its segments are marked for deletion by the caller (retention)."""
    if not db.in_transaction:
        raise RuntimeError("audio write outside transaction")
    require_actor(db, actor)
    visit = _visit(db, visit_id)
    if not refused(db, visit_id):
        db.execute("INSERT INTO visit_audio_refusals(visit_id,patient_id,actor,created_at) VALUES(?,?,?,?)",
                   (visit_id, visit["patient_id"], actor, time.time()))
        audit(db, actor, "audio.refuse", visit_id, None, {"patient_id": visit["patient_id"]})
    return visit


def refuse_meeting_tx(db, registry, meeting_id, *, actor, actor_context=None, now=None):
    """Record that this conference/meeting is not recorded and mark existing segments deleted ('refused')."""
    if not db.in_transaction:
        raise RuntimeError("audio write outside transaction")
    now = time.time() if now is None else now
    require_actor(db, actor)
    if actor_context is not None and actor_context.get("staff_id") is not None and actor_context.get("staff_id") != actor:
        raise ValueError("actor_required")
    meeting = _meeting(db, meeting_id)
    if not meeting_refused(db, meeting_id):
        db.execute(
            "INSERT INTO meeting_audio_refusals(meeting_id,patient_id,actor,created_at) VALUES(?,?,?,?)",
            (meeting_id, meeting["patient_id"], actor, now),
        )
        audit(db, actor, "audio.refuse", meeting_id, None,
              {"meeting_id": meeting_id, "patient_id": meeting["patient_id"]})
    import homecare_audio_retention as retention
    deleted_ids = retention.discard_tx(
        db, reason="refused", meeting_id=meeting_id, actor=actor, registry=registry, now=now,
    )
    return {
        "meeting_id": meeting_id,
        "patient_id": meeting["patient_id"],
        "refused": True,
        "deleted_audio_ids": deleted_ids,
        "deleted_segments": len(deleted_ids),
    }
