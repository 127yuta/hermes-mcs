"""訪問の会話の録音（api/hc/audio…）の handler。登録と段階は homecare_api の READS・WRITES が持つ（#1421）。

規則は渡す先が持つ（同意は homecare_audio_consent、受け口は homecare_audio）。ここは要求の値を渡し、取引の区切りを決めるだけ。
訪問で指す経路は、範囲の確かめを取引の中でもう一度行う（取引の外で読んだ範囲は、書く時には変わっていることがある）。
"""
import homecare_audio as audio
import homecare_audio_consent as consent
import homecare_links as links
from homecare_records import record_id as _id
from homecare_store import transaction


def _visit_id(db, values, ctx):
    """要求が指す訪問。制限起動では、範囲外の訪問と存在しない訪問を同じ符号で拒む。"""
    visit_id = _id(values.get("visit"))
    links.require_row_patient_scope(db, "visits", "visit_id", visit_id, ctx.allowed)
    return visit_id


# ---- 同意 ----

def read_consent(db, params, ctx):
    patient_id = _id(params.get("patient"))
    return {"patient_id": patient_id, "consent": consent.latest(db, patient_id),
            "history": consent.history(db, patient_id), "recording_enabled": audio.recording_enabled(db),
            "choices": {"recipient": consent.RECIPIENTS, "recording": consent.DECISIONS, "cloud_text": consent.CLOUD}}


def write_consent_record(db, body, op, ctx):
    with transaction(db):
        row, _previous = consent.record_tx(db, _id(body.get("patient")), body.get("values"),
                                           expected_version=body.get("expected_version"), actor=body.get("actor"),
                                           allowed=ctx.allowed)
    return {"record": row}


def write_consent_revoke(db, body, op, ctx):
    with transaction(db):
        row, _previous = consent.revoke_tx(db, _id(body.get("patient")), revoked_on=body.get("revoked_on"),
                                           expected_version=body.get("expected_version"), actor=body.get("actor"),
                                           allowed=ctx.allowed)
    return {"record": row}


# ---- 訪問の録音 ----

def read_status(db, params, ctx):
    return audio.status(db, _visit_id(db, params, ctx))


def write_start(db, body, op, ctx):
    with transaction(db):
        return {"segment": audio.start_tx(db, _visit_id(db, body, ctx), actor=body.get("actor"),
                                          actor_context=ctx.actor_context)}


def write_piece(db, body, op, ctx):
    with transaction(db):
        return audio.piece_tx(db, _visit_id(db, body, ctx), _id(body.get("audio")), body.get("seq"), body.get("pcm"),
                              actor=body.get("actor"), actor_context=ctx.actor_context)


def write_stop(db, body, op, ctx):
    with transaction(db):
        return {"segment": audio.stop_tx(db, _visit_id(db, body, ctx), _id(body.get("audio")), body.get("last_seq"),
                                         actor=body.get("actor"))}


def write_refuse(db, body, op, ctx):
    with transaction(db):
        visit_id = _visit_id(db, body, ctx)
        audio.refuse_tx(db, visit_id, actor=body.get("actor"))
    return {"visit_id": visit_id, "refused": True}
