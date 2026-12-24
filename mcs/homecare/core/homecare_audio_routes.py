"""訪問の会話の録音（api/hc/audio…）の handler。登録と段階は homecare_api の READS・WRITES が持つ（#1421）。

規則は渡す先が持つ（同意は homecare_audio_consent）。ここは要求の値を渡し、取引の区切りを決めるだけ。
"""
import homecare_audio_consent as consent
import homecare_settings
from homecare_records import record_id as _id
from homecare_store import transaction

ENABLED_KEY = "core.audio.recording_enabled"


def recording_enabled(db):
    """Whether the office turned recording on; a missing or broken value counts as off."""
    return homecare_settings.stored_value(db, homecare_settings.CORE_SCHEMA, ENABLED_KEY) is True


# ---- 同意 ----

def read_consent(db, params, ctx):
    patient_id = _id(params.get("patient"))
    return {"patient_id": patient_id, "consent": consent.latest(db, patient_id),
            "history": consent.history(db, patient_id), "recording_enabled": recording_enabled(db),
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
