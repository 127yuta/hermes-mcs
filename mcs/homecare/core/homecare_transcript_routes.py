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
import homecare_audio_diarization_store as diarization
import homecare_links as links
import homecare_registry
import homecare_transcript_curation as curation
import homecare_transcript_projections as projections
import homecare_transcription as transcription
from homecare_records import InvalidFields, record_id as _id, require_actor
from homecare_store import Conflict, audit, read_snapshot, transaction
from snapshot_access import table_exists

PAGE = 100
CLIP_SAMPLES = 10 * audio.SAMPLE_RATE
LISTEN_WINDOW = 3600  # seconds: one staff member hearing one recording again within this is not recorded again
_LISTED = ("ready", "silent", "offsite_excluded")
# 訂正・聞取不能・要確認の履歴がある発言にだけ足す欄。text は認識原文のまま変えない。
_CORRECTION_FIELDS = ("raw_text", "confirmed_text", "position_map", "active_corrections", "inaudible_spans",
                      "needs_check_spans", "correction_version", "latest_correction_version", "is_corrected")


def _visit(db, params, ctx):
    """The visit named by the request, inside the launch scope, and belonging to the named patient. The scope is
    checked first, so a restricted launch gets one answer for an id outside it and an id that does not exist."""
    visit_id = _id(params.get("visit"))
    links.require_row_patient_scope(db, "visits", "visit_id", visit_id, ctx.allowed)
    row = db.execute("SELECT patient_id FROM visits WHERE visit_id=?", (visit_id,)).fetchone()
    if row is None or row["patient_id"] != _id(params.get("patient")):
        raise ValueError("not_found")
    return visit_id, row["patient_id"]


def _meeting(db, params, ctx):
    """The meeting named by the request, inside the launch scope, and belonging to the named patient."""
    meeting_id = _id(params.get("meeting"))
    links.require_row_patient_scope(db, "patient_meetings", "meeting_id", meeting_id, ctx.allowed)
    row = db.execute("SELECT patient_id FROM patient_meetings WHERE meeting_id=?", (meeting_id,)).fetchone()
    if row is None or row["patient_id"] != _id(params.get("patient")):
        raise ValueError("not_found")
    return meeting_id, row["patient_id"]


def _is_meeting(params) -> bool:
    return isinstance(params, dict) and params.get("meeting") not in (None, "") and params.get("visit") in (None, "")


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


def _refuse_unused(params, *names):
    """受け付けて無視すると効いたように見えるので、使わない引数は断る。"""
    unused = [name for name in names if name in params]
    if unused:
        raise InvalidFields(unused)


def _sound_kept(row, now):
    return row["state"] != "deleted" and row["delete_after"] > now


def read_transcript(db, params, ctx):
    """Every recording of the visit or meeting with its text's state. A recording whose sound is gone is listed while
    its text is kept; one with neither is not listed. Why the sound cannot be heard is not said."""
    if _is_meeting(params):
        meeting_id, patient_id = _meeting(db, params, ctx)
        if audio.caller_blocker(db, ctx.actor_context) is not None and db.execute(
                "SELECT 1 FROM visit_audio WHERE meeting_id=? LIMIT 1", (meeting_id,)).fetchone() is None:
            return {"meeting_id": meeting_id, "patient_id": patient_id, "recordings": []}
        _signed_in(db, ctx)
        return transcription.meeting_transcript(db, meeting_id, actor_context=ctx.actor_context)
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
        refusal = transcription.refusal(db, row["audio_id"]) if state in ("failed", "unprocessed") else None
        recordings.append({
            "audio_id": row["audio_id"], "version": text["version"] if text else None, "state": state,
            "segment_count": text["segment_count"] if text and state in _LISTED else 0,
            "created_at": row["created_at"], "samples": row["samples"], "has_gap": bool(row["has_gap"]),
            "playable": audio.playable(db, row, now=now), "message": text["message"] if text else "",
            "retryable": refusal == "",
            "blocked_reason": refusal if refusal in transcription.EXPLAINED_REFUSALS else ""})
    states = diarization.listed_states(
        db, [(item["audio_id"], item["version"], item["state"]) for item in recordings], now=now)
    for item in recordings:
        item["diarization_state"] = states[item["audio_id"]]
    return {"visit_id": visit_id, "patient_id": patient_id, "recordings": recordings}


def _with_corrections(db, page, *, patient_id, visit_id, audio_id, version, allowed):
    """訂正の履歴がある発言に、確認文と訂正の全項目を足す。サインインと患者範囲は呼出元が確認済み。"""
    if not page or not table_exists(db, "visit_transcript_corrections"):
        return page
    edited = {row[0] for row in db.execute(
        "SELECT DISTINCT segment_n FROM visit_transcript_corrections "
        "WHERE audio_id=? AND transcript_version=? AND segment_n BETWEEN ? AND ?",
        (audio_id, version, page[0]["n"], page[-1]["n"]))}
    out = []
    for item in page:
        if item["n"] in edited:
            view = curation.confirmed_segment_view(
                db, patient_id=patient_id, visit_id=visit_id, audio_id=audio_id, transcript_version=version,
                segment_n=item["n"], allowed=allowed, internal_check=True)
            item = {**item, **{key: view[key] for key in _CORRECTION_FIELDS}}
        out.append(item)
    return out


def _with_assigned_speakers(db, page, *, patient_id, visit_id, audio_id, version, ctx):
    """職員が話者の役割か発言ごとの話者を割り当てた発言に、いま有効な話者 ``speakers`` を足す。

    2つ目の値は、話者分離のやり直しなどで使えなくなった役割があり、付け直しが必要か。"""
    if not page or not any(
            table_exists(db, table) and db.execute(
                f"SELECT 1 FROM {table} WHERE audio_id=? AND transcript_version=? LIMIT 1", (audio_id, version)).fetchone()
            for table in ("visit_transcript_speaker_roles", "visit_transcript_segment_speakers")):
        return page, False
    view = curation.effective_speakers_for_segments(
        db, patient_id=patient_id, visit_id=visit_id, audio_id=audio_id, transcript_version=version,
        segment_ns=[item["n"] for item in page], actor_context=ctx.actor_context, allowed=ctx.allowed)
    assigned = {seg["segment_n"]: seg["spans"] for seg in view["segments"]
                if any(span["source"] in ("speaker_role", "segment_override") for span in seg["spans"])}
    return ([{**item, "speakers": assigned[item["n"]]} if item["n"] in assigned else item for item in page],
            view["roles_need_reassign"])


def read_segments(db, params, ctx):
    """One page (at most 100) of one recording's statements after ``after``. A version that is no longer the
    current one reads as not found, as every other read of a changed record does."""
    _refuse_unused(params, "limit")
    if _is_meeting(params):
        meeting_id, _patient = _meeting(db, params, ctx)
        _signed_in(db, ctx)
        after = _count(params.get("after"), "after", default=-1)
        later = transcription.segments(db, None, _id(params.get("audio")), _id(params.get("version")),
                                       after=after, limit=PAGE + 1, meeting_id=meeting_id)
        page = later[:PAGE]
        return {"items": page, "next": page[-1]["n"] if len(later) > PAGE else None}
    visit_id, patient_id = _visit(db, params, ctx)
    _signed_in(db, ctx)
    after = _count(params.get("after"), "after", default=-1)
    audio_id, version = _id(params.get("audio")), _id(params.get("version"))
    later = transcription.segments(db, visit_id, audio_id, version, after=after, limit=PAGE + 1)
    page = _with_corrections(db, later[:PAGE], patient_id=patient_id, visit_id=visit_id, audio_id=audio_id,
                             version=version, allowed=ctx.allowed)
    page, need_reassign = _with_assigned_speakers(
        db, page, patient_id=patient_id, visit_id=visit_id, audio_id=audio_id, version=version, ctx=ctx)
    return {"items": page, "next": page[-1]["n"] if len(later) > PAGE else None,
            **({"roles_need_reassign": True} if need_reassign else {})}


def read_clip(db, params, ctx):
    """At most 10 seconds of one statement's sound, from ``offset`` samples into it. Only a signed-in staff member
    hears it (the visit's staff member or not); a recording that may not be heard reads as not found."""
    is_meeting = _is_meeting(params)
    if is_meeting:
        target_id, _patient = _meeting(db, params, ctx)
    else:
        target_id, _patient = _visit(db, params, ctx)
    _signed_in(db, ctx)
    audio_id, version, n = _id(params.get("audio")), _id(params.get("version")), _count(
        params.get("segment"), "segment", default=None)
    if n is None:
        raise InvalidFields(["segment"])
    offset = _count(params.get("offset"), "offset", default=0)
    if is_meeting:
        row = db.execute("SELECT * FROM visit_audio WHERE audio_id=? AND meeting_id=?", (audio_id, target_id)).fetchone()
    else:
        row = db.execute("SELECT * FROM visit_audio WHERE audio_id=? AND visit_id=?", (audio_id, target_id)).fetchone()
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
    is_meeting = _is_meeting(params)
    with read_snapshot(db):
        clip = read_clip(db, params, ctx)
    with transaction(db):
        # The scope, the sign-in or the consent may have changed during the read: asked again under the write lock.
        if is_meeting:
            target_id, patient_id = _meeting(db, params, ctx)
        else:
            target_id, patient_id = _visit(db, params, ctx)
        _signed_in(db, ctx)
        if is_meeting:
            row = db.execute("SELECT * FROM visit_audio WHERE audio_id=? AND meeting_id=?",
                             (clip["audio_id"], target_id)).fetchone()
            audit_payload = {"patient_id": patient_id, "meeting_id": target_id}
        else:
            row = db.execute("SELECT * FROM visit_audio WHERE audio_id=? AND visit_id=?",
                             (clip["audio_id"], target_id)).fetchone()
            audit_payload = {"patient_id": patient_id, "visit_id": target_id}
        if row is None or not audio.playable(db, row):
            raise ValueError("not_found")
        # Another request may have recorded this listen while the file was being read.
        now = time.time()
        if not db.execute("SELECT 1 FROM audit_events WHERE kind='audio.listen' AND entity_id=? AND actor_staff_id=? "
                          "AND at>? AND at<=? LIMIT 1", (clip["audio_id"], staff, now - LISTEN_WINDOW, now)).fetchone():
            audit(db, staff, "audio.listen", clip["audio_id"], None, audit_payload)
    return clip


def write_transcribe(db, body, op, ctx):
    """Queue an unprocessed recording or retry a failure after checking eligibility again. Like reading the text, it
    is for the signed-in staff member only, and the body's actor is that member itself."""
    actor = body.get("actor")
    if _is_meeting(body):
        with transaction(db):
            meeting_id = _id(body.get("meeting"))
            links.require_row_patient_scope(db, "patient_meetings", "meeting_id", meeting_id, ctx.allowed)
            extra = {"expected_version": body["expected_version"]} if "expected_version" in body else {}
            return transcription.enqueue_meeting_tx(
                db, meeting_id, _id(body.get("audio")),
                actor=actor, actor_context=ctx.actor_context, **extra,
            )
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
        if row["state"] not in (None, "failed"):
            raise Conflict("audio_not_allowed")
        if not transcription.enqueue(db, audio_id, retry=(row["state"] == "failed")):
            raise Conflict(transcription.refusal(db, audio_id) or "audio_not_allowed")
        audit(db, actor, "audio.transcribe", audio_id, None, {"visit_id": visit_id})
    return {"audio_id": audio_id, "queued": True}


def read_segment_speakers(db, params, ctx):
    """当該ページの話者範囲のみをバッチ取得し、既存の items/next と文字版は変更しない（#1682）。"""
    visit_id, patient_id = _visit(db, params, ctx)
    after = _count(params.get("after"), "after", default=-1)
    limit = _count(params.get("limit"), "limit", default=PAGE)
    return projections.read_segment_speakers(
        db, visit_id, patient_id, _id(params.get("audio")), _id(params.get("version")),
        after=after, limit=limit, actor_context=ctx.actor_context, allowed=ctx.allowed,
    )


def read_mark_resolutions(db, params, ctx):
    """認識済み発言へ訪問中の印を対応付けて返す（#1691）。"""
    visit_id, patient_id = _visit(db, params, ctx)
    return projections.resolve_marks_for_transcript(
        db, visit_id, patient_id, _id(params.get("audio")), _id(params.get("version")),
        actor_context=ctx.actor_context, allowed=ctx.allowed,
    )


def read_review_summary(db, params, ctx):
    """閲覧許可内の複数訪問について文字起こしの確認再開状態を一括集約する（#1692）。

    確認状態はサインインした職員のもの。画面が送る ``staff`` は同じ職員でなければ断る。"""
    _signed_in(db, ctx)
    _refuse_unused(params, "visit_ids", "include_all_staff")
    if params.get("staff") not in (None, "", str(ctx.actor_context["staff_id"])):
        raise InvalidFields(["staff"])
    raw_ids = [s for s in (params.get("visits") or "").split(",") if s]
    visit_ids = [_id(v) for v in raw_ids]
    return projections.review_summary_for_visits(
        db, visit_ids, staff_id=ctx.actor_context["staff_id"], allowed=ctx.allowed,
        include_all_staff=params.get("all_staff") == "1",
    )


def write_review_state(db, body, op, ctx):
    """職員・訪問・録音・文字版単位の確認状態を保存する（#1692）。"""
    with transaction(db):
        return {"review": projections.set_review_state_tx(
            db, staff_id=body.get("actor"), patient_id=_id(body.get("patient")),
            visit_id=_id(body.get("visit")), audio_id=_id(body.get("audio")),
            transcript_version=_id(body.get("transcript_version")), state=body.get("state"),
            last_segment_n=body.get("last_segment_n"), last_mark_id=body.get("last_mark_id"),
            expected_version=body.get("expected_version"), actor_context=ctx.actor_context,
            allowed=ctx.allowed,
        )}


def read_transcript_speakers(db, params, ctx):
    """録音内の匿名話者役割・発言例外・機械原判定を優先順位付きで返す（#1693）。"""
    visit_id, patient_id = _visit(db, params, ctx)
    _signed_in(db, ctx)
    return curation.effective_speakers_for_segments(
        db, patient_id=patient_id, visit_id=visit_id,
        audio_id=_id(params.get("audio")), transcript_version=_id(params.get("version")),
        actor_context=ctx.actor_context, allowed=ctx.allowed,
    )


def read_confirmed_segment(db, params, ctx):
    """原文・確認文・位置対応マップ・訂正履歴を返す（#1695）。"""
    visit_id, patient_id = _visit(db, params, ctx)
    _signed_in(db, ctx)
    _refuse_unused(params, "correction_version", "include_history")
    seg_n = _count(params.get("segment"), "segment", default=None)
    if seg_n is None:
        raise InvalidFields(["segment"])
    return curation.confirmed_segment_view(
        db, patient_id=patient_id, visit_id=visit_id,
        audio_id=_id(params.get("audio")), transcript_version=_id(params.get("version")),
        segment_n=seg_n, actor_context=ctx.actor_context, allowed=ctx.allowed,
    )


def write_speaker_role(db, body, op, ctx):
    """録音内の匿名話者へ役割と任意表示名を追記する（#1693）。"""
    with transaction(db):
        return curation.set_speaker_role_tx(
            db, patient_id=_id(body.get("patient")), visit_id=_id(body.get("visit")),
            audio_id=_id(body.get("audio")), transcript_version=_id(body.get("transcript_version")),
            speaker_label=body.get("speaker_label"), role=body.get("role"),
            display_name=body.get("display_name", ""),
            # 版を送らない古い画面は版0とし、現行版のない録音も含めて照合で断る。
            diarization_version=body.get("diarization_version") or 0,
            expected_version=body.get("expected_version", 0),
            operation_id=body.get("operation_id"),
            actor=body.get("actor"), actor_context=ctx.actor_context, allowed=ctx.allowed,
        )


def write_segment_speaker(db, body, op, ctx):
    """発言単位・発言範囲ごとの手動話者例外を追記する（#1693）。"""
    with transaction(db):
        return curation.set_segment_speaker_tx(
            db, patient_id=_id(body.get("patient")), visit_id=_id(body.get("visit")),
            audio_id=_id(body.get("audio")), transcript_version=_id(body.get("transcript_version")),
            segment_n=body.get("segment_n"), char_start=body.get("char_start"),
            char_end=body.get("char_end"), role=body.get("role"),
            speaker_label=body.get("speaker_label", ""), display_name=body.get("display_name", ""),
            subject_role=body.get("subject_role", "unknown"), certainty=body.get("certainty", "direct"),
            expected_version=body.get("expected_version", 0),
            operation_id=body.get("operation_id"),
            actor=body.get("actor"), actor_context=ctx.actor_context, allowed=ctx.allowed,
        )


def write_correction(db, body, op, ctx):
    """認識原文を保持したまま訂正・元戻し・聞取不能・要確認を追記する（#1695）。"""
    heard = body.get("heard_audio", False)
    if type(heard) is not bool:
        raise InvalidFields(["heard_audio"])
    with transaction(db):
        return curation.add_correction_tx(
            db, patient_id=_id(body.get("patient")), visit_id=_id(body.get("visit")),
            audio_id=_id(body.get("audio")), transcript_version=_id(body.get("transcript_version")),
            segment_n=body.get("segment_n"), char_start=body.get("char_start"),
            char_end=body.get("char_end"), action=body.get("action"),
            corrected_text=body.get("corrected_text", ""),
            reverts_correction_id=body.get("reverts_correction_id"),
            heard_audio=heard,
            original_digest=body.get("original_digest"),
            expected_version=body.get("expected_version", 0),
            operation_id=body.get("operation_id"),
            actor=body.get("actor"), actor_context=ctx.actor_context, allowed=ctx.allowed,
        )


# 会話の文字は同意の取消し・音声の削除の後も読める。音は選んだ発言の中だけで、サインインした職員だけ。
READS = {
    "transcript": homecare_registry.read(read_transcript, subject="patient"),
    "transcript-segments": homecare_registry.read(read_segments, subject="patient"),
    "transcript-segment-speakers": homecare_registry.read(read_segment_speakers, subject="patient"),
    "transcript-marks": homecare_registry.read(read_mark_resolutions, subject="patient"),
    "transcript-review-summary": homecare_registry.read(read_review_summary, subject="office"),
    "transcript-speakers": homecare_registry.read(read_transcript_speakers, subject="patient"),
    "transcript-segment-confirmed": homecare_registry.read(read_confirmed_segment, subject="patient"),
    "audio-clip": homecare_registry.read(serve_clip, subject="patient"),
}
# 文字にできなかった録音を、人の頼みでもう一度だけ待ち行列へ戻す（録音を止めるのと同じ段階）。
_VISIT = (("visit", "visits", "visit_id", False),)
_TARGET = _VISIT + (("meeting", "patient_meetings", "meeting_id", False),)
WRITES = {
    "audio.transcribe": homecare_registry.write(write_transcribe, level="nonclinical_write", row_refs=_TARGET),
    "audio.review.save": homecare_registry.write(write_review_state, level="nonclinical_write", row_refs=_VISIT),
    "audio.transcript.speaker_role": homecare_registry.write(write_speaker_role, level="nonclinical_write", row_refs=_VISIT),
    "audio.transcript.segment_speaker": homecare_registry.write(write_segment_speaker, level="nonclinical_write", row_refs=_VISIT),
    "audio.transcript.correction": homecare_registry.write(write_correction, level="nonclinical_write", row_refs=_VISIT),
}
ROW_REFS = homecare_registry.row_references(WRITES)
DIRECT = frozenset()
ERRORS = frozenset()
