"""訪問の会話の録音（api/hc/audio…）の handler。登録と段階は homecare_api の READS・WRITES が持つ（#1421）。

規則は渡す先が持つ（同意は homecare_audio_consent、受け口は homecare_audio、消すのは homecare_audio_retention）。ここは要求の値を渡し、取引の区切りを決めるだけ。
訪問で指す経路は、範囲の確かめを取引の中でもう一度行う（取引の外で読んだ範囲は、書く時には変わっていることがある）。
"""
import homecare_audio as audio
import homecare_audio_consent as consent
import homecare_audio_diarization_store as diarization
import homecare_audio_live_policy as live_policy
import homecare_audio_manager as audio_manager
import homecare_audio_retention as retention
import homecare_links as links
import homecare_scope
import homecare_transcript_curation as curation
import homecare_transcript_projections as projections
from homecare_records import record_id as _id
from homecare_store import Conflict, transaction


def _visit_id(db, values, ctx):
    """要求が指す訪問。制限起動では、範囲外の訪問と存在しない訪問を同じ符号で拒む。"""
    visit_id = _id(values.get("visit"))
    links.require_row_patient_scope(db, "visits", "visit_id", visit_id, ctx.allowed)
    return visit_id


def _meeting_id(db, values, ctx):
    """要求が指すカンファレンス・会議。制限起動では範囲外を同じ符号で拒む。"""
    meeting_id = _id(values.get("meeting"))
    links.require_row_patient_scope(db, "patient_meetings", "meeting_id", meeting_id, ctx.allowed)
    return meeting_id


def _is_meeting_request(values) -> bool:
    return isinstance(values, dict) and values.get("meeting") not in (None, "") and values.get("visit") in (None, "")


# ---- 同意 ----

def read_consent(db, params, ctx):
    patient_id = _id(params.get("patient"))
    answer = {"patient_id": patient_id, "consent": consent.latest(db, patient_id),
              "history": consent.history(db, patient_id), "recording_enabled": audio.recording_enabled(db),
              "choices": {"recipient": consent.RECIPIENTS, "recording": consent.DECISIONS}}
    # Present only where the office turned the feature on: that is what makes the screen ask and show it (#2093).
    if live_policy.switched_on(db, live_policy.LIVE_PREVIEW_KEY):
        answer["live_preview_explained_versions"] = sorted(consent.live_preview_explained_versions(db, patient_id))
    return answer


def _withdrawn(db, row, previous, actor):
    """A change that takes the recording consent away deletes the patient's sound in the same transaction, whatever
    the form it took (a revocation, or a new "declined"). The text made from it is kept (owner, 2026-12-24)."""
    if previous is None or previous["recording"] != "agreed" or row["recording"] == "agreed":
        return []
    return retention.discard_tx(db, reason="revoked", patient_id=row["patient_id"], actor=actor)


def _after_withdrawal(db, deleted):
    """Only after commit may the files be removed. The screen never calls pending segments gone."""
    return {"deleted_segments": len(deleted), "pending_segments": retention.purge_ids(db, deleted)}


def write_consent_record(db, body, op, ctx):
    actor = body.get("actor")
    with audio.consent_change(db, ctx.registry):
        row, previous = consent.record_tx(db, _id(body.get("patient")), body.get("values"),
                                          expected_version=body.get("expected_version"), actor=actor,
                                          allowed=ctx.allowed)
        deleted = _withdrawn(db, row, previous, actor)
    return {"record": row, **_after_withdrawal(db, deleted)}


def write_consent_revoke(db, body, op, ctx):
    actor = body.get("actor")
    with audio.consent_change(db, ctx.registry):
        row, previous = consent.revoke_tx(db, _id(body.get("patient")), revoked_on=body.get("revoked_on"),
                                          expected_version=body.get("expected_version"), actor=actor,
                                          allowed=ctx.allowed)
        deleted = _withdrawn(db, row, previous, actor)
    return {"record": row, **_after_withdrawal(db, deleted)}


def read_diarization_consent(db, params, ctx):
    patient_id = _id(params.get("patient"))
    answer = {
        "patient_id": patient_id,
        "consent": diarization.latest(db, patient_id),
        "history": diarization.history(db, patient_id),
        "pending_diarizations": diarization.pending_diarizations(db, patient_id),
        "diarization_enabled": diarization.diarization_enabled(db),
        "allowed": diarization.allowed(
            db, patient_id, actor_context=ctx.actor_context, allowed_projects=ctx.allowed,
        ),
        "choices": {"recipient": diarization.RECIPIENTS, "decision": diarization.DECISIONS},
        "policy_notes": diarization.CONSENT_POLICY_NOTES,
    }
    if live_policy.switched_on(db, live_policy.LIVE_SPEAKER_KEY):
        answer["live_speaker_explained_versions"] = sorted(
            diarization.live_speaker_explained_versions(db, patient_id))
    return answer


def _diarization_consent_result_tx(db, row, previous, actor, registry):
    """Return the patient's outstanding count, including earlier expirations even when no purge ran."""
    patient_id = row["patient_id"]
    purged = 0
    if previous is not None and previous["decision"] == "agreed" and row["decision"] != "agreed":
        purged = diarization.purge_diarization_spans_tx(db, registry=registry, patient_id=patient_id)["purged"]
        curation.purge_expired_roles_tx(
            db, reason="diarization_revoked", patient_id=patient_id, actor=actor, registry=registry,
        )
    return {"record": row, "purged_diarizations": purged,
            "pending_diarizations": diarization.pending_diarizations(db, patient_id)}


def write_diarization_consent_record(db, body, op, ctx):
    actor = body.get("actor")
    with audio.consent_change(db, ctx.registry):
        row, previous = diarization.record_tx(
            db, _id(body.get("patient")), body.get("values"),
            expected_version=body.get("expected_version"), actor=actor, allowed=ctx.allowed,
        )
        return _diarization_consent_result_tx(db, row, previous, actor, ctx.registry)


def write_diarization_consent_revoke(db, body, op, ctx):
    actor = body.get("actor")
    with audio.consent_change(db, ctx.registry):
        row, previous = diarization.revoke_tx(
            db, _id(body.get("patient")), revoked_on=body.get("revoked_on"),
            expected_version=body.get("expected_version"), actor=actor, allowed=ctx.allowed,
        )
        return _diarization_consent_result_tx(db, row, previous, actor, ctx.registry)


# ---- 訪問・会議の録音 ----

def read_status(db, params, ctx):
    if _is_meeting_request(params):
        return audio.meeting_status(db, _meeting_id(db, params, ctx), actor_context=ctx.actor_context)
    return audio.status(db, _visit_id(db, params, ctx), actor_context=ctx.actor_context)


def write_start(db, body, op, ctx):
    if _is_meeting_request(body):
        with transaction(db):
            return {"segment": audio.start_meeting_tx(
                db, ctx.registry, _meeting_id(db, body, ctx),
                body.get("expected_meeting_version"), body.get("consent_id"),
                actor=body.get("actor"), actor_context=ctx.actor_context,
            )}
    with transaction(db):
        return {"segment": audio.start_tx(db, _visit_id(db, body, ctx), actor=body.get("actor"),
                                          actor_context=ctx.actor_context,
                                          expected_version=body.get("expected_visit_version"),
                                          consent_id=body.get("consent_id"))}


def write_piece(db, body, op, ctx):
    """A piece that may not be added closes its segment with a gap; the close is committed, then the piece refused."""
    if _is_meeting_request(body):
        with transaction(db):
            answer = audio.piece_meeting_tx(
                db, _meeting_id(db, body, ctx), _id(body.get("audio")), body.get("seq"), body.get("pcm"),
                actor=body.get("actor"), actor_context=ctx.actor_context,
            )
    else:
        with transaction(db):
            answer = audio.piece_tx(db, _visit_id(db, body, ctx), _id(body.get("audio")), body.get("seq"), body.get("pcm"),
                                    actor=body.get("actor"), actor_context=ctx.actor_context)
    if "closed" in answer:
        raise Conflict(answer["closed"])
    return answer


def write_stop(db, body, op, ctx):
    received_at = ctx.stop_received_at
    if _is_meeting_request(body):
        with transaction(db):
            return {"segment": audio.stop_meeting_tx(
                db, _meeting_id(db, body, ctx), _id(body.get("audio")), body.get("last_seq"),
                actor=body.get("actor"), actor_context=ctx.actor_context, reason=body.get("reason", "stopped"),
                received_at=received_at,
            )}
    with transaction(db):
        return {"segment": audio.stop_tx(db, _visit_id(db, body, ctx), _id(body.get("audio")), body.get("last_seq"),
                                         actor=body.get("actor"), actor_context=ctx.actor_context,
                                         reason=body.get("reason"), received_at=received_at)}


def write_refuse(db, body, op, ctx):
    actor = body.get("actor")
    if _is_meeting_request(body):
        with audio.consent_change(db, ctx.registry):
            meeting_id = _meeting_id(db, body, ctx)
            res = audio.refuse_meeting_tx(db, ctx.registry, meeting_id, actor=actor, actor_context=ctx.actor_context)
        return {"meeting_id": meeting_id, "refused": True, **_after_withdrawal(db, res["deleted_audio_ids"])}
    with audio.consent_change(db, ctx.registry):
        visit_id = _visit_id(db, body, ctx)
        audio.refuse_tx(db, visit_id, actor=actor)
        deleted = retention.discard_tx(db, reason="refused", visit_id=visit_id, actor=actor)
    return {"visit_id": visit_id, "refused": True, **_after_withdrawal(db, deleted)}


def read_recordings(db, params, ctx):
    """訪問・カンファレンス双方の録音一覧を権限・範囲内で返す（録音管理画面）。"""
    pid = _id(params["patient"]) if params.get("patient") else None
    scope, actor = homecare_scope.ledger_scope(params)
    selected = homecare_scope.visit_filter(db, scope, actor=actor)
    raw_limit = params.get("limit")
    raw_offset = params.get("offset")
    limit = int(raw_limit) if isinstance(raw_limit, str) and raw_limit.isdecimal() else 50
    offset = int(raw_offset) if isinstance(raw_offset, str) and raw_offset.isdecimal() else 0
    return audio_manager.list_recordings(
        db, registry=ctx.registry, allowed=ctx.allowed, actor_context=ctx.actor_context,
        context=params.get("context") or "all", state=params.get("state") or "all",
        patient_id=pid, patient_ids=selected, query=params.get("q") or "", limit=limit, offset=offset,
        inference_runs=getattr(ctx, "inference_runs", None),
    )


def read_recording_detail(db, params, ctx):
    """1件の録音の進捗・文字起こし・要約の詳細を権限・範囲内で返す（録音管理画面）。"""
    audio_id = _id(params.get("audio"))
    links.require_row_patient_scope(db, "visit_audio", "audio_id", audio_id, ctx.allowed)
    raw_cursor = params.get("cursor")
    raw_limit = params.get("limit")
    cursor = int(raw_cursor) if isinstance(raw_cursor, str) and raw_cursor.isdecimal() else None
    limit = int(raw_limit) if isinstance(raw_limit, str) and raw_limit.isdecimal() else 80
    return audio_manager.get_recording_detail(
        db, audio_id, registry=ctx.registry, allowed=ctx.allowed,
        actor_context=ctx.actor_context, cursor=cursor, limit=limit,
        inference_runs=getattr(ctx, "inference_runs", None),
    )


def read_stop_summary(db, params, ctx):
    """停止後の受領済み範囲・送信未確認・欠け・文字化待ち・印一覧を返す（#1691）。"""
    visit_id = _visit_id(db, params, ctx)
    sent = params.get("client_sent_samples")
    return projections.recording_stop_summary(
        db, visit_id, _id(params.get("patient")), _id(params.get("audio")),
        client_sent_samples=int(sent) if isinstance(sent, str) and sent.isdecimal() else None,
        actor_context=ctx.actor_context, allowed=ctx.allowed,
    )


def write_mark_add(db, body, op, ctx):
    """録音中または停止直後に訪問中の「ここに印」を記録する（#1691）。"""
    with transaction(db):
        return {"mark": projections.add_mark_tx(
            db, visit_id=_visit_id(db, body, ctx), patient_id=_id(body.get("patient")),
            audio_id=_id(body.get("audio")), sample_offset=body.get("sample_offset"),
            client_seq=body.get("client_seq"), operation_id=body.get("operation_id"),
            label=body.get("label", ""), actor=body.get("actor"),
            actor_context=ctx.actor_context, allowed=ctx.allowed,
        )}
