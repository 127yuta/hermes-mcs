"""訪問の会話の文字と、選んだ発言の音（api/hc/transcript…）の handler と登録（#1421 #1422）。

登録と段階は末尾の表で宣言し、homecare_routes_extensions が homecare_api の表へ合流させる（#1198）。

文字と音はサインインした職員だけに返す。文字は同意を取り消した後も、音声を消した後も見られる（所有者 2026-12-24）。音は、まだ聞ける録音（homecare_audio.playable）
の、選んだ1つの発言の中だけを最大10秒ずつ返す。範囲はサーバーが発言から決め、呼出し側の任意の範囲は受けない。
音はサインインした職員だけに返し、応答は端末に残さない（no-store。画面は Web Audio で鳴らして捨てる）。
音を返すときは、写真の閲覧と同じく、聞いた記録（患者・訪問・録音・職員・日時）を先に監査に書き、書けなければ返さない。
話者を推測して出す処理は持たない。
"""
import base64
import time

import homecare_audio as audio
import homecare_links as links
import homecare_registry
import homecare_transcription as transcription
from homecare_records import InvalidFields, record_id as _id, require_actor
from homecare_store import Conflict, audit, read_snapshot, transaction

PAGE = 100
CLIP_SAMPLES = 10 * audio.SAMPLE_RATE
LISTEN_WINDOW = 3600  # seconds: one staff member hearing one recording again within this is not recorded again
_LISTED = ("ready", "silent", "offsite_excluded")


def _visit(db, params, ctx):
    """The visit named by the request, inside the launch scope, and belonging to the named patient. The scope is
    checked first, so a restricted launch gets one answer for an id outside it and an id that does not exist."""
    visit_id = _id(params.get("visit"))
    links.require_row_patient_scope(db, "visits", "visit_id", visit_id, ctx.allowed)
    row = db.execute("SELECT patient_id FROM visits WHERE visit_id=?", (visit_id,)).fetchone()
    if row is None or row["patient_id"] != _id(params.get("patient")):
        raise ValueError("not_found")
    return visit_id, row["patient_id"]


def _signed_in(db, ctx):
    """The text and the sound are for a signed-in, active staff member's device only (owner, 2026-12-24), the visit's
    staff member or not. Asked after the scope, so a restricted launch still gets one answer for every id."""
    reason = audio.caller_blocker(db, ctx.actor_context)
    if reason is not None:
        raise ValueError(reason)


def _count(value, field, *, default):
    """A non-negative whole number from the query, or ``default`` when it is left out."""
    if value in (None, ""):
        return default
    if not (isinstance(value, str) and value.isascii() and value.isdecimal()) or len(value) > 12:
        raise InvalidFields([field])
    return int(value)


def _sound_kept(row, now):
    return row["state"] != "deleted" and row["delete_after"] > now


def read_transcript(db, params, ctx):
    """Every recording of the visit with its text's state. A recording whose sound is gone is listed while its text
    is kept; one with neither is not listed. Why the sound cannot be heard is not said."""
    visit_id, patient_id = _visit(db, params, ctx)
    if audio.caller_blocker(db, ctx.actor_context) is not None and db.execute(
            "SELECT 1 FROM visit_audio WHERE visit_id=? LIMIT 1", (visit_id,)).fetchone() is None:
        # Nothing was recorded for this visit: an empty list, so a launch without a sign-in shows nothing at all.
        return {"visit_id": visit_id, "patient_id": patient_id, "recordings": []}
    _signed_in(db, ctx)
    now = time.time()
    texts = {row["audio_id"]: row for row in transcription.status(db, visit_id)}
    recordings = []
    for row in db.execute("SELECT * FROM visit_audio WHERE visit_id=? ORDER BY audio_id", (visit_id,)):
        text = texts.get(row["audio_id"])
        if row["state"] == "recording" and _sound_kept(row, now):
            state = "recording"
        else:
            state = text["state"] if text else "unprocessed"
        if state not in _LISTED and not _sound_kept(row, now):
            continue
        recordings.append({
            "audio_id": row["audio_id"], "version": text["version"] if text else None, "state": state,
            "segment_count": text["segment_count"] if text and state in _LISTED else 0,
            "created_at": row["created_at"], "samples": row["samples"], "has_gap": bool(row["has_gap"]),
            "playable": audio.playable(db, row, now=now), "message": text["message"] if text else "",
            "retryable": state in ("failed", "unprocessed") and transcription.retryable(db, row["audio_id"])})
    return {"visit_id": visit_id, "patient_id": patient_id, "recordings": recordings}


def read_segments(db, params, ctx):
    """One page (at most 100) of one recording's statements after ``after``. A version that is no longer the
    current one reads as not found, as every other read of a changed record does."""
    visit_id, _patient = _visit(db, params, ctx)
    _signed_in(db, ctx)
    after = _count(params.get("after"), "after", default=-1)
    later = transcription.segments(db, visit_id, _id(params.get("audio")), _id(params.get("version")),
                                   after=after, limit=PAGE + 1)
    page = later[:PAGE]
    return {"items": page, "next": page[-1]["n"] if len(later) > PAGE else None}


def read_clip(db, params, ctx):
    """At most 10 seconds of one statement's sound, from ``offset`` samples into it. Only a signed-in staff member
    hears it (the visit's staff member or not); a recording that may not be heard reads as not found."""
    visit_id, _patient = _visit(db, params, ctx)
    _signed_in(db, ctx)
    audio_id, version, n = _id(params.get("audio")), _id(params.get("version")), _count(
        params.get("segment"), "segment", default=None)
    if n is None:
        raise InvalidFields(["segment"])
    offset = _count(params.get("offset"), "offset", default=0)
    row = db.execute("SELECT * FROM visit_audio WHERE audio_id=? AND visit_id=?", (audio_id, visit_id)).fetchone()
    if row is None or not audio.playable(db, row):
        raise ValueError("not_found")
    statement = db.execute(
        "SELECT s.start_sample,s.end_sample FROM visit_transcript_segments s JOIN visit_transcripts t USING(audio_id) "
        "WHERE s.audio_id=? AND s.n=? AND t.version=? AND t.state='ready'", (audio_id, n, version)).fetchone()
    if statement is None:
        raise ValueError("not_found")
    start = statement["start_sample"] + offset
    end = min(statement["end_sample"], start + CLIP_SAMPLES, row["samples"])
    if start >= end:
        raise ValueError("not_found")
    data = audio.read_samples(db, row, start, end - start)
    return {"audio_id": audio_id, "version": version, "segment": n, "sample_rate": audio.SAMPLE_RATE,
            "start_sample": start, "end_sample": end,
            "next_offset": end - statement["start_sample"] if end < min(statement["end_sample"], row["samples"]) else None,
            "pcm": base64.b64encode(data).decode("ascii")}


def serve_clip(db, params, ctx):
    """``read_clip`` with the listen recorded, as a file view is (homecare_files.serve): the sound is read in one
    snapshot, the record is written in its own transaction, and the sound is returned only once that committed. The
    board alone counts: a listen of the same recording by the same staff member recorded within the last hour is
    not recorded again (one play reads many 10-second clips); after that it is. Only who, when, and which patient,
    visit and recording are kept."""
    staff = (ctx.actor_context or {}).get("staff_id")
    with read_snapshot(db):
        clip = read_clip(db, params, ctx)
    with transaction(db):
        # The scope, the sign-in or the consent may have changed during the read: asked again under the write lock.
        visit_id, patient_id = _visit(db, params, ctx)
        _signed_in(db, ctx)
        row = db.execute("SELECT * FROM visit_audio WHERE audio_id=? AND visit_id=?",
                         (clip["audio_id"], visit_id)).fetchone()
        if row is None or not audio.playable(db, row):
            raise ValueError("not_found")
        # Another request may have recorded this listen while the file was being read.
        now = time.time()
        if not db.execute("SELECT 1 FROM audit_events WHERE kind='audio.listen' AND entity_id=? AND actor_staff_id=? "
                          "AND at>? AND at<=? LIMIT 1", (clip["audio_id"], staff, now - LISTEN_WINDOW, now)).fetchone():
            audit(db, staff, "audio.listen", clip["audio_id"], None, {"patient_id": patient_id, "visit_id": visit_id})
    return clip


def write_transcribe(db, body, op, ctx):
    """Queue an unprocessed recording or retry a failure after checking eligibility again. Like reading the text, it
    is for the signed-in staff member only, and the body's actor is that member itself."""
    actor = body.get("actor")
    with transaction(db):
        require_actor(db, actor)
        visit_id = _id(body.get("visit"))
        links.require_row_patient_scope(db, "visits", "visit_id", visit_id, ctx.allowed)
        _signed_in(db, ctx)
        if ctx.actor_context.get("staff_id") != actor:
            raise ValueError("auth_required")
        audio_id = _id(body.get("audio"))
        row = db.execute("SELECT t.version,t.state FROM visit_audio a LEFT JOIN visit_transcripts t USING(audio_id) "
                         "WHERE a.audio_id=? AND a.visit_id=?", (audio_id, visit_id)).fetchone()
        if row is None:
            raise ValueError("not_found")
        if "expected_version" not in body or body["expected_version"] != row["version"]:
            raise Conflict("version_conflict")
        if row["state"] not in (None, "failed") or not transcription.enqueue(
                db, audio_id, retry=(row["state"] == "failed")):
            raise Conflict("audio_not_allowed")
        audit(db, actor, "audio.transcribe", audio_id, None, {"visit_id": visit_id})
    return {"audio_id": audio_id, "queued": True}


# 会話の文字は同意の取消し・音声の削除の後も読める。音は選んだ発言の中だけで、サインインした職員だけ。
READS = {
    "transcript": homecare_registry.read(read_transcript, subject="patient"),
    "transcript-segments": homecare_registry.read(read_segments, subject="patient"),
    "audio-clip": homecare_registry.read(serve_clip, subject="patient"),
}
# 文字にできなかった録音を、人の頼みでもう一度だけ待ち行列へ戻す（録音を止めるのと同じ段階）。
WRITES = {"audio.transcribe": homecare_registry.write(write_transcribe, level="nonclinical_write")}
ROW_REFS = {"audio.transcribe": (("visit", "visits", "visit_id", False),)}
DIRECT = frozenset()
ERRORS = frozenset()
