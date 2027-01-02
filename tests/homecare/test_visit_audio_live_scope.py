"""録音中の機能の説明範囲（#2093）: 同意の行に「説明した」があるときだけ含め、書いていない行は不明のままにする。

完全合成の台帳だけを使う。音声・模型・実推論は使わない。
"""
import sqlite3

import pytest

import homecare_api
import homecare_audio_consent as consent
import homecare_audio_diarization_store as diarization
import homecare_audio_live_policy as policy
import homecare_links as links
import homecare_modules
import homecare_records as records
import homecare_store
import homecare_testkit
import homecare_transcription
import homecare_visits as visits
from homecare_store import transaction
from test_visit_audio_live_policy import REGISTRY, World, codes, session, set_switch

PREVIEW, BOTH, NOTHING = {"live_preview"}, {"live_preview", "live_speaker"}, set()
SWITCHES = (policy.LIVE_PREVIEW_KEY, policy.LIVE_SPEAKER_KEY)


@pytest.fixture(autouse=True)
def transcription_ready(monkeypatch):
    monkeypatch.setattr(homecare_transcription, "ready", lambda db, **kwargs: True)


def add_patient(db, actor, project=11):
    patient = records.create(db, "patient", {"name": "合成 花子", "phone": "0"}, actor=actor,
                             registry=REGISTRY)["patient_id"]
    links.link(db, patient, project, actor=actor)
    return patient


def person(db):
    """仮字幕と仮話者の設定を有効にした事業所の、職員と患者。"""
    actor = records.create(db, "staff", {"name": "合成 職員"}, actor=None, registry=REGISTRY)["staff_id"]
    for key in SWITCHES:
        set_switch(db, actor, key)
    return actor, add_patient(db, actor)


def write(db, actor, patient, op, current, **body):
    version = current["version"] if current else 0
    return homecare_api.write(db, op, {"actor": actor, "patient": patient, "expected_version": version, **body},
                              registry=REGISTRY, allowed=None)["record"]


def recording(explained=None, decision="agreed"):
    def step(db, actor, patient):
        values = {"explained_on": visits.site_today(), "recipient": "self", "recording": decision}
        if explained is not None:
            values["live_preview_explained"] = explained
        return write(db, actor, patient, "audio-consent.record", consent.latest(db, patient), values=values)
    return step


def speaker(explained=None, decision="agreed"):
    def step(db, actor, patient):
        values = {"explained_on": visits.site_today(), "explanation_version": "v1", "recipient": "self",
                  "decision": decision}
        if explained is not None:
            values["live_speaker_explained"] = explained
        return write(db, actor, patient, "audio-diarization-consent.record", diarization.latest(db, patient),
                     values=values)
    return step


def revoke_recording(db, actor, patient):
    return write(db, actor, patient, "audio-consent.revoke", consent.latest(db, patient),
                 revoked_on=visits.site_today())


def revoke_speaker(db, actor, patient):
    return write(db, actor, patient, "audio-diarization-consent.revoke", diarization.latest(db, patient),
                 revoked_on=visits.site_today())


@pytest.mark.parametrize("steps, scope", [
    ([], NOTHING),
    ([recording()], NOTHING),
    ([recording(False)], NOTHING),
    ([recording(True)], PREVIEW),
    ([recording(), speaker(True)], NOTHING),
    ([recording(True), speaker()], PREVIEW),
    ([recording(True), speaker(True)], BOTH),
    ([recording(True), speaker(True), speaker(decision="declined")], PREVIEW),
    ([recording(True), speaker(True), revoke_speaker], PREVIEW),
    ([recording(True), speaker(True), speaker()], PREVIEW),
    ([recording(True), speaker(True), revoke_recording], NOTHING),
    ([recording(True), recording(decision="declined")], NOTHING),
    ([recording(True), recording()], NOTHING),
    ([recording(True), revoke_recording, recording()], NOTHING),
    ([recording(), recording(True)], PREVIEW),
], ids=["no_consent", "unexplained", "explained_no", "explained", "speaker_alone", "speaker_unexplained", "both",
        "speaker_declined", "speaker_revoked", "speaker_retaken_without", "revoked", "declined", "retaken_without",
        "retaken_after_revoke", "retaken_with"])
def test_only_what_the_latest_consents_say_is_covered(db, steps, scope):
    actor, patient = person(db)
    for step in steps:
        step(db, actor, patient)
    assert consent.explained_live_scope(db, patient) == scope


@pytest.mark.parametrize("step, field", [
    (recording(True, "declined"), "live_preview_explained"),
    (recording("true"), "live_preview_explained"),
    (recording(1), "live_preview_explained"),
    (speaker(True, "declined"), "live_speaker_explained"),
    (speaker("true"), "live_speaker_explained"),
    (speaker(1), "live_speaker_explained"),
], ids=["recording_declined", "recording_text", "recording_number", "speaker_declined", "speaker_text",
        "speaker_number"])
def test_a_scope_that_is_not_a_yes_to_an_agreement_is_refused_without_a_row(db, step, field):
    actor, patient = person(db)
    with pytest.raises(records.InvalidFields) as refused:
        step(db, actor, patient)
    assert refused.value.fields == [field]
    assert consent.history(db, patient) == [] and diarization.history(db, patient) == []


@pytest.mark.parametrize("table, decision_column, extra, column", [
    ("audio_consents", "recording", {}, "live_preview_explained"),
    ("audio_diarization_consents", "decision", {"explanation_version": "v1"}, "live_speaker_explained"),
], ids=["recording", "speaker"])
@pytest.mark.parametrize("decision, value", [("declined", 1), ("revoked", 1), ("agreed", 2)])
def test_the_ledger_keeps_the_scope_off_anything_but_an_agreement(db, table, decision_column, extra, column,
                                                                  decision, value):
    actor, patient = person(db)
    row = {"patient_id": patient, "version": 1, "explained_on": "2026-01-01", "recipient": "self",
           decision_column: decision, "revoked_on": "2026-01-02" if decision == "revoked" else None,
           "actor": actor, "created_at": 1, column: value, **extra}
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        db.execute(f"INSERT INTO {table}({','.join(row)}) VALUES({','.join('?' * len(row))})", tuple(row.values()))


def test_the_row_shape_is_unchanged_and_the_audit_keeps_a_yes_or_no_only_where_it_was_asked(db):
    actor, patient = person(db)
    rows = [recording()(db, actor, patient), recording(False)(db, actor, patient),
            recording(True)(db, actor, patient), speaker()(db, actor, patient), speaker(True)(db, actor, patient)]
    assert not any(key.endswith("_explained") for row in rows for key in row)

    def audited(kind, key):
        found = db.execute("SELECT after_json FROM audit_events WHERE kind=? ORDER BY rowid", (kind,)).fetchall()
        return [(f'"{key}": true' in row[0], f'"{key}": false' in row[0]) for row in found]

    assert audited("audio_consent.record", "live_preview_explained") == [
        (False, False), (False, True), (True, False)]
    assert audited("audio_diarization_consent.record", "live_speaker_explained") == [(False, False), (True, False)]


def test_what_was_explained_to_one_patient_says_nothing_about_another(db):
    actor, patient = person(db)
    other = add_patient(db, actor, 12)
    for step in (recording(True), speaker(True)):
        step(db, actor, patient)
    for step in (recording(), speaker()):
        step(db, actor, other)
    assert consent.explained_live_scope(db, patient) == BOTH
    assert consent.explained_live_scope(db, other) == NOTHING
    assert consent.live_preview_explained_versions(db, other) == NOTHING
    assert diarization.live_speaker_explained_versions(db, other) == NOTHING


@pytest.mark.parametrize("step, off, field", [
    (recording, policy.LIVE_PREVIEW_KEY, "live_preview_explained"),
    (speaker, policy.LIVE_SPEAKER_KEY, "live_speaker_explained"),
    (speaker, policy.LIVE_PREVIEW_KEY, "live_speaker_explained"),
], ids=["recording", "speaker", "speaker_without_preview"])
def test_a_yes_is_not_stored_while_the_office_does_not_offer_the_feature(db, step, off, field):
    actor, patient = person(db)
    set_switch(db, actor, off, False)
    with pytest.raises(records.InvalidFields) as refused:
        step(True)(db, actor, patient)
    assert refused.value.fields == [field]
    assert consent.history(db, patient) == [] and diarization.history(db, patient) == []
    assert step(False)(db, actor, patient)["version"] == 1


@pytest.mark.parametrize("route, off, answer_key, step", [
    ("audio-consent", policy.LIVE_PREVIEW_KEY, "live_preview_explained_versions", recording),
    ("audio-diarization-consent", policy.LIVE_SPEAKER_KEY, "live_speaker_explained_versions", speaker),
    ("audio-diarization-consent", policy.LIVE_PREVIEW_KEY, "live_speaker_explained_versions", speaker),
], ids=["recording", "speaker", "speaker_without_preview"])
def test_the_screen_is_told_of_the_scope_only_while_the_feature_is_offered(db, route, off, answer_key, step):
    actor, patient = person(db)
    step()(db, actor, patient)
    step(True)(db, actor, patient)

    def read():
        return homecare_api.read(db, route, {"patient": str(patient)}, registry=REGISTRY, allowed=None)

    assert read()[answer_key] == [2]
    set_switch(db, actor, off, False)
    assert answer_key not in read()


def test_an_older_ledger_is_read_and_written_and_its_consents_stay_unknown(tmp_path):
    core = homecare_testkit.through(homecare_modules.CORE, "audio_diarization_consent", tmp_path / "core_0086")
    path = tmp_path / "legacy.db"
    db = homecare_store.connect(path, (core, *REGISTRY.modules[1:]))
    try:
        actor, patient = person(db)
        with pytest.raises(records.InvalidFields):
            recording(True)(db, actor, patient)
        recording(False)(db, actor, patient)
        values = {"explained_on": visits.site_today(), "explanation_version": "v1", "recipient": "self",
                  "decision": "agreed"}
        with pytest.raises(records.InvalidFields), transaction(db):
            diarization.record_tx(db, patient, {**values, "live_speaker_explained": True},
                                  expected_version=0, actor=actor)
        with transaction(db):
            diarization.record_tx(db, patient, values, expected_version=0, actor=actor)
        assert consent.explained_live_scope(db, patient) == NOTHING
        assert consent.live_preview_explained_versions(db, patient) == NOTHING
        assert diarization.live_speaker_explained_versions(db, patient) == NOTHING
    finally:
        db.close()
    db = homecare_testkit.connect(path)
    try:
        assert db.execute("SELECT live_preview_explained FROM audio_consents").fetchall()[0][0] == 0
        assert db.execute("SELECT live_speaker_explained FROM audio_diarization_consents").fetchall()[0][0] == 0
        assert consent.explained_live_scope(db, patient) == NOTHING
    finally:
        db.close()


def decide(world, **overrides):
    """判定は説明範囲の代役を渡さず、同意の行から読ませる。"""
    values = {"phase": "start", "demo": False, "actor_context": session(world.actor), "visit_id": world.visit,
              "capabilities": world.source.capabilities, "config_digest": "c" * 64, **overrides}
    return policy.decide(world.db, **values)


def test_an_explained_consent_removes_only_the_unknown_scope(db):
    world = World(db)
    unknown = "scope_unknown"
    assert codes(decide(world)) == (None, None, unknown, unknown, unknown)
    recording(True)(db, world.actor, world.patient)
    assert codes(decide(world)) == (None, None, None, None, unknown)
    speaker(True)(db, world.actor, world.patient)
    assert codes(decide(world)) == (None,) * 5
    assert codes(decide(world, capabilities=policy.no_capabilities)) == (
        None, None, "not_approved", "not_approved", "not_approved")
    set_switch(db, world.actor, policy.LIVE_PREVIEW_KEY, False)
    assert codes(decide(world)) == (None, None, "off", "off", "off")
