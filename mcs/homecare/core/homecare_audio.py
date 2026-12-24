"""訪問中に録った会話の音声（#1421）: 受け口と区間の状態。音声は導入先の Mac の中だけに置く。

端末は録りながら1秒ずつの PCM（16 kHz・モノラル・符号付き16ビット）を送り、ここは届いた順に1つのファイルへ足す。
端末には受け取った位置だけを返し、音声そのものは返さない。録ってよいか（設定・同意・その訪問の断り・訪問の状態）は
開始のときだけでなく、片を受けるたびに確かめる。音声のファイルは台帳のバックアップに入らない homecare_audio/ に置き、
名前はランダムで、監査・応答・エラーに名前も中身も写さない。消す処理は homecare_audio_retention が持つ。
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import os
import re
import secrets
import stat
import time

import homecare_audio_consent as consent
import homecare_files
import homecare_settings
import homecare_visits as visits
from homecare_records import InvalidFields, require_actor
from homecare_store import Conflict, audit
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
# A device cannot deliver more sound than time has passed since the start (plus a little for buffering).
CLOCK_SLACK_SECONDS = 10
KEEP_DAYS = 30
_PUBLIC = ("audio_id,visit_id,patient_id,state,version,next_seq,samples,has_gap,created_at,updated_at,delete_after,"
           "record_confirmed_at,deleted_at,deleted_reason")


def recording_enabled(db):
    """Whether the office turned recording on; a missing or broken value counts as off."""
    return homecare_settings.stored_value(db, homecare_settings.CORE_SCHEMA, ENABLED_KEY) is True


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


def public(row):
    """A segment as the screen sees it: no file name, no content."""
    out = {key: row[key] for key in _PUBLIC.split(",")}
    out["seconds"] = row["samples"] // SAMPLE_RATE
    out["has_gap"] = bool(row["has_gap"])
    return out


def _row(db, visit_id, audio_id):
    row = db.execute(f"SELECT {_PUBLIC},actor,consent_id,storage_key,last_digest FROM visit_audio "
                     "WHERE audio_id=? AND visit_id=?", (audio_id, visit_id)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return row


def _visit(db, visit_id):
    if not positive(visit_id):
        raise InvalidFields(["visit"])
    row = db.execute("SELECT visit_id,patient_id,status,visit_date,version FROM visits WHERE visit_id=?",
                     (visit_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return row


def refused(db, visit_id):
    return db.execute("SELECT 1 FROM visit_audio_refusals WHERE visit_id=?", (visit_id,)).fetchone() is not None


def blocker(db, visit, *, starting, today=None):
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
    return None


def _visit_samples(db, visit_id):
    return db.execute("SELECT coalesce(sum(samples),0) FROM visit_audio WHERE visit_id=? AND state<>'deleted'",
                      (visit_id,)).fetchone()[0]


def _live(row, now):
    """A recording segment counts as live only while pieces keep arriving and its keeping period has not passed."""
    return row["state"] == "recording" and now - row["updated_at"] <= IDLE_SECONDS and row["delete_after"] > now


def status(db, visit_id, *, actor_context=None, now=None):
    """What the visit screen needs: may this visit be recorded (``blocked``), may the caller record it
    (``caller_blocked``), the live segment, and every segment's state. A start is offered only when both allow it."""
    now = time.time() if now is None else now
    visit = _visit(db, visit_id)
    rows = db.execute(f"SELECT {_PUBLIC} FROM visit_audio WHERE visit_id=? ORDER BY audio_id", (visit_id,)).fetchall()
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
    reason = blocker(db, visit, starting=True)
    if reason is None and _visit_samples(db, visit_id) >= VISIT_MAX_SAMPLES:
        reason = "too_long"
    caller = caller_blocker(db, actor_context)
    return {"visit_id": visit_id, "patient_id": visit["patient_id"], "recording_enabled": recording_enabled(db),
            "consent_agreed": consent.recording_consent(db, visit["patient_id"]) is not None,
            "blocked": reason, "caller_blocked": caller, "can_start": reason is None and caller is None and live is None,
            "live": live, "segments": segments,
            "piece_max_samples": PIECE_MAX_SAMPLES, "sample_rate": SAMPLE_RATE, "idle_seconds": IDLE_SECONDS}


def close_idle(db, visit_id, now):
    """A recording left silent (a lost connection, a restart) is closed with a hole before anything new starts."""
    from homecare_transcription import enqueue

    rows = db.execute("UPDATE visit_audio SET state='interrupted',has_gap=1,version=version+1,updated_at=? "
                      "WHERE (? IS NULL OR visit_id=?) AND state='recording' AND updated_at<? RETURNING audio_id",
                      (now, visit_id, visit_id, now - IDLE_SECONDS)).fetchall()
    for row in rows:
        enqueue(db, row["audio_id"])


def playable(db, row, *, now=None):
    """May this segment's sound still be read? Only while it is kept (not deleted, not past its keeping period),
    finished, the visit is not refused, and the patient's consent is still the one it was recorded under. The screen
    is told only yes or no; why the sound is gone (withdrawal, refusal, expiry) is not said."""
    now = time.time() if now is None else now
    if row["state"] not in ("sealed", "interrupted") or row["deleted_at"] is not None or row["purged_at"] is not None:
        return False
    if row["delete_after"] <= now or row["samples"] <= 0 or refused(db, row["visit_id"]):
        return False
    holder = consent.recording_consent(db, row["patient_id"])
    return holder is not None and holder["consent_id"] == row["consent_id"]


def read_samples(db, row, start, count):
    """``count`` samples of the segment's file from ``start``, read without following a link and only from the private
    file whose size matches the ledger. A missing or changed file reads as not found, never as other content."""
    if not (0 <= start and 0 < count and start + count <= row["samples"]) or not _KEY.fullmatch(row["storage_key"]):
        raise ValueError("not_found")
    directory = open_root(db)
    try:
        try:
            fd = os.open(row["storage_key"], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        except FileNotFoundError:
            raise ValueError("not_found") from None
    finally:
        os.close(directory)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid()
                or info.st_size != row["samples"] * SAMPLE_BYTES):
            raise ValueError("not_found")
        data = os.pread(fd, count * SAMPLE_BYTES, start * SAMPLE_BYTES)
    finally:
        os.close(fd)
    if len(data) != count * SAMPLE_BYTES:
        raise ValueError("not_found")
    return data


def caller_blocker(db, actor_context):
    """Why the caller may not record, or None. Recording runs only for a signed-in, active staff member: a launch
    without a sign-in never opens a microphone. The screen asks this before it asks for the microphone."""
    context = actor_context or {}
    if context.get("auth_method") != "session":
        return "auth_required"
    try:
        require_actor(db, context.get("staff_id"))
    except ValueError as error:
        return str(error)
    return None


def _require_session(db, actor_context, actor):
    """The writer is the signed-in staff member itself (the body's actor cannot stand in for the session)."""
    reason = caller_blocker(db, actor_context)
    if reason is not None:
        raise ValueError(reason)
    if actor_context.get("staff_id") != actor:
        raise ValueError("auth_required")


def _floor(db):
    floor = homecare_settings.stored_value(db, homecare_settings.CORE_SCHEMA, "core.security.upload_free_floor_mb")
    if floor is None:
        raise ValueError("upload_floor_invalid")
    return floor


def start_tx(db, visit_id, *, actor, actor_context, now=None):
    """Open a new segment for the visit; the empty file is made inside the caller's write transaction."""
    if not db.in_transaction:
        raise RuntimeError("audio write outside transaction")
    now = time.time() if now is None else now
    require_actor(db, actor)
    _require_session(db, actor_context, actor)
    visit = _visit(db, visit_id)
    reason = blocker(db, visit, starting=True)
    if reason == "disabled":
        raise ValueError("module_disabled")
    if reason is not None:
        raise Conflict("audio_not_allowed")
    close_idle(db, visit_id, now)
    if db.execute("SELECT 1 FROM visit_audio WHERE visit_id=? AND state='recording'", (visit_id,)).fetchone():
        raise Conflict("audio_not_allowed")  # another device is recording this visit right now
    if _visit_samples(db, visit_id) >= VISIT_MAX_SAMPLES:
        raise Conflict("audio_too_long")
    floor = _floor(db)
    key = secrets.token_hex(16)
    fd = open_root(db, create=True)
    try:
        if not homecare_files.enough_free(root_for(db), PIECE_MAX_SAMPLES * SAMPLE_BYTES, floor_mb=floor):
            raise ValueError("disk_full")
        os.close(os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd))
    finally:
        os.close(fd)
    holder = consent.recording_consent(db, visit["patient_id"])
    audio_id = db.execute(
        "INSERT INTO visit_audio(visit_id,patient_id,consent_id,actor,state,storage_key,created_at,updated_at,"
        "delete_after) VALUES(?,?,?,?,'recording',?,?,?,?)",
        (visit_id, visit["patient_id"], holder["consent_id"], actor, key, now, now,
         now + KEEP_DAYS * 86400)).lastrowid
    audit(db, actor, "audio.start", audio_id, None, {"visit_id": visit_id, "consent_id": holder["consent_id"]})
    return public(_row(db, visit_id, audio_id))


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
    fd = open_root(db)
    try:
        out = os.open(key, os.O_WRONLY | os.O_NOFOLLOW, dir_fd=fd)
    finally:
        os.close(fd)
    try:
        found = os.fstat(out)
        if not stat.S_ISREG(found.st_mode) or found.st_size < offset:
            raise ValueError("file_missing")
        os.ftruncate(out, offset)
        written = os.pwrite(out, data, offset)
        if written != len(data):
            raise OSError("short write")
        os.fsync(out)
    finally:
        os.close(out)


def piece_tx(db, visit_id, audio_id, seq, pcm, *, actor, actor_context, now=None):
    """Add one piece in order. The same last piece sent again gets the same answer; anything else out of order is refused."""
    if not db.in_transaction:
        raise RuntimeError("audio write outside transaction")
    now = time.time() if now is None else now
    require_actor(db, actor)
    _require_session(db, actor_context, actor)
    if type(seq) is not int or seq < 0:
        raise InvalidFields(["seq"])
    data = _decode(pcm)
    visit = _visit(db, visit_id)
    row = _row(db, visit_id, audio_id)
    if row["actor"] != actor or row["patient_id"] != visit["patient_id"]:
        raise Conflict("audio_not_allowed")
    digest = hashlib.sha256(data).hexdigest()
    if row["state"] == "recording" and seq == row["next_seq"] - 1 and digest == row["last_digest"]:
        return {"audio_id": audio_id, "next_seq": row["next_seq"], "seconds": row["samples"] // SAMPLE_RATE}
    if blocker(db, visit, starting=False) is not None or row["consent_id"] != consent.recording_consent(
            db, visit["patient_id"])["consent_id"]:
        raise Conflict("audio_not_allowed")
    if not _live(row, now) or seq != row["next_seq"]:
        raise Conflict("audio_out_of_order")
    samples = len(data) // SAMPLE_BYTES
    if _visit_samples(db, visit_id) + samples > VISIT_MAX_SAMPLES:
        raise Conflict("audio_too_long")
    if row["samples"] + samples > (now - row["created_at"] + CLOCK_SLACK_SECONDS) * SAMPLE_RATE:
        raise Conflict("audio_out_of_order")
    if not homecare_files.enough_free(root_for(db), len(data), floor_mb=_floor(db)):
        raise ValueError("disk_full")
    _append(db, row["storage_key"], row["samples"] * SAMPLE_BYTES, data)
    db.execute("UPDATE visit_audio SET samples=samples+?,next_seq=next_seq+1,last_digest=?,updated_at=? "
               "WHERE audio_id=?", (samples, digest, now, audio_id))
    return {"audio_id": audio_id, "next_seq": row["next_seq"] + 1, "seconds": (row["samples"] + samples) // SAMPLE_RATE}


def stop_tx(db, visit_id, audio_id, last_seq, *, actor, now=None):
    """Close a segment; it is whole only when the device's last piece is the last one received. Stopping is always allowed."""
    if not db.in_transaction:
        raise RuntimeError("audio write outside transaction")
    now = time.time() if now is None else now
    require_actor(db, actor)
    if type(last_seq) is not int or last_seq < -1:
        raise InvalidFields(["last_seq"])
    row = _row(db, visit_id, audio_id)
    if row["state"] == "recording":
        whole = last_seq == row["next_seq"] - 1 and _live(row, now)
        state = "sealed" if whole else "interrupted"
        db.execute("UPDATE visit_audio SET state=?,has_gap=max(has_gap,?),version=version+1,updated_at=? "
                   "WHERE audio_id=?", (state, 0 if whole else 1, now, audio_id))
        audit(db, actor, "audio.stop", audio_id, None,
              {"visit_id": visit_id, "state": state, "samples": row["samples"], "has_gap": not whole})
    from homecare_transcription import enqueue
    enqueue(db, audio_id)
    return public(_row(db, visit_id, audio_id))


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
