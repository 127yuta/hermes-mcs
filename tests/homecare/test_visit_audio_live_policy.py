"""録音中の機能の判定（#2093）: 既定はすべて不可で、仮表示だけの失効と録音自体の失効を分ける。

完全合成の台帳だけを使う。音声・模型・実推論は使わず、承認済み能力と説明範囲は呼出し回数を数える代役で渡す。
"""
import time

import pytest

import homecare_api
import homecare_audio as audio
import homecare_audio_diarization_store as diarization
import homecare_audio_live_policy as policy
import homecare_catalog
import homecare_links as links
import homecare_records as records
import homecare_transcription
import homecare_visits as visits
from homecare_store import transaction

REGISTRY = homecare_catalog.registry(["pharmacy"])
TAG = "a" * 32
ALL = ("live_preview", "precompute", "live_speaker")
OK = (None, None, None, None, None)


@pytest.fixture(autouse=True)
def transcription_ready(monkeypatch):
    monkeypatch.setattr(homecare_transcription, "ready", lambda db, **kwargs: True)


class Source:
    """承認済み能力と説明範囲の代役。呼ばれた回数を数える。"""

    def __init__(self):
        self.scopes, self.abilities, self.calls = {"live_preview", "live_speaker"}, set(ALL), 0

    def explained(self, db, patient_id):
        self.calls += 1
        return self.scopes

    def capabilities(self):
        self.calls += 1
        return self.abilities


def session(actor, tag=TAG):
    return {"staff_id": actor, "resident": True, "auth_method": "session", "session_tag": tag}


def set_switch(db, actor, key, value=True):
    raw = "true" if value else "false"
    if db.execute("SELECT 1 FROM homecare_settings WHERE key=?", (key,)).fetchone():
        db.execute("UPDATE homecare_settings SET value_json=?,version=version+1 WHERE key=?", (raw, key))
    else:
        db.execute("INSERT INTO homecare_settings(key,module,value_json,updated_by,updated_at,created_at)"
                   " VALUES(?,'core',?,?,1,1)", (key, raw, actor))


def write(db, actor, op, body):
    return homecare_api.write(db, op, {"actor": actor, **body}, registry=REGISTRY, allowed=None,
                              actor_context=session(actor))


def new_visit(db, actor, patient, start_time="09:00"):
    return visits.create(db, REGISTRY, {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit",
                                        "visit_date": visits.site_today(), "start_time": start_time,
                                        "status": "planned"}, actor=actor)["visit_id"]


class World:
    def __init__(self, db):
        self.db, self.source = db, Source()
        self.audio_id = None  # start() の後に入れる
        self.actor = records.create(db, "staff", {"name": "合成 職員", "qualifications": ["pharmacy.pharmacist"]},
                                    actor=None, registry=REGISTRY)["staff_id"]
        self.other = records.create(db, "staff", {"name": "合成 二郎", "qualifications": ["pharmacy.pharmacist"]},
                                    actor=self.actor, registry=REGISTRY)["staff_id"]
        self.patient = records.create(db, "patient", {"name": "合成 花子", "phone": "0"}, actor=self.actor,
                                      registry=REGISTRY)["patient_id"]
        links.link(db, self.patient, 11, actor=self.actor)
        self.visit = new_visit(db, self.actor, self.patient)
        for key in (audio.ENABLED_KEY, diarization.DIARIZATION_ENABLED_KEY, policy.LIVE_PREVIEW_KEY,
                    policy.PRECOMPUTE_KEY, policy.LIVE_SPEAKER_KEY):
            set_switch(db, self.actor, key)
        self.consent = write(db, self.actor, "audio-consent.record", {
            "patient": self.patient, "expected_version": 0,
            "values": {"explained_on": visits.site_today(), "recipient": "self", "recording": "agreed"}})["record"]
        with transaction(db):
            diarization.record_tx(db, self.patient, {
                "explained_on": visits.site_today(), "explanation_version": "v1", "recipient": "self",
                "decision": "agreed"}, expected_version=0, actor=self.actor)

    def start(self):
        version = self.db.execute("SELECT version FROM visits WHERE visit_id=?", (self.visit,)).fetchone()[0]
        return write(self.db, self.actor, "audio.start", {
            "visit": self.visit, "expected_visit_version": version,
            "consent_id": self.consent["consent_id"]})["segment"]["audio_id"]

    def decide(self, **overrides):
        values = {"phase": "start", "demo": False, "actor_context": session(self.actor), "visit_id": self.visit,
                  "capabilities": self.source.capabilities, "explained": self.source.explained,
                  "config_digest": "c" * 64, **overrides}
        return policy.decide(self.db, **values)

    def running(self, **overrides):
        return self.decide(phase=overrides.pop("phase", "respond"), audio_id=self.audio_id, **overrides)


def revoke_diarization(w):
    with transaction(w.db):
        diarization.revoke_tx(w.db, w.patient, revoked_on=visits.site_today(), expected_version=1, actor=w.actor)


@pytest.fixture
def world(db):
    return World(db)


def codes(decision):
    return (decision.recording, *(getattr(decision, name) for name in policy.FEATURES))


def test_everything_allowed_only_when_every_condition_holds(world):
    assert codes(world.decide()) == OK
    assert world.decide().generation is None
    world.audio_id = world.start()
    for phase in policy.PHASES[1:]:
        decision = world.running(phase=phase)
        assert codes(decision) == OK and decision.generation and decision.speaker_generation


def test_without_approval_or_explained_scope_nothing_live_is_allowed(world):
    # 既定の引数（承認も説明範囲も渡されない）は仮表示系を許さない
    decision = policy.decide(world.db, phase="start", demo=False, actor_context=session(world.actor),
                             visit_id=world.visit)
    assert codes(decision) == (None, None, "scope_unknown", "scope_unknown", "scope_unknown")
    decision = policy.decide(world.db, phase="start", demo=False, actor_context=session(world.actor),
                             visit_id=world.visit, explained=world.source.explained)
    assert codes(decision) == (None, None, "not_approved", "not_approved", "not_approved")


@pytest.mark.parametrize("change, expected", [
    (lambda w: set_switch(w.db, w.actor, policy.LIVE_PREVIEW_KEY, False), (None, None, "off", None, None)),
    (lambda w: set_switch(w.db, w.actor, policy.PRECOMPUTE_KEY, False), (None, "not_checked", None, "off", None)),
    (lambda w: set_switch(w.db, w.actor, diarization.DIARIZATION_ENABLED_KEY, False),
     (None, None, None, None, "no_diarization")),
    (lambda w: w.source.scopes.discard("live_preview"),
     (None, "not_checked", "scope_unknown", "scope_unknown", None)),
    (lambda w: w.source.scopes.discard("live_speaker"), (None, None, None, None, "scope_unknown")),
    (lambda w: w.source.abilities.discard("precompute"), (None, "not_checked", None, "not_approved", None)),
    (lambda w: w.source.abilities.discard("live_speaker"), (None, None, None, None, "not_approved")),
    (lambda w: revoke_diarization(w), (None, None, None, None, "no_diarization")),
], ids=["preview_off", "precompute_off", "diarization_off", "preview_unexplained", "speaker_unexplained",
        "precompute_unapproved", "speaker_unapproved", "diarization_revoked"])
def test_one_live_permission_missing_keeps_the_recording(world, change, expected):
    world.audio_id = world.start()
    change(world)
    assert codes(world.running()) == expected


def test_saved_transcription_unready_refuses_a_new_recording_but_not_a_running_one(world, monkeypatch):
    world.audio_id = world.start()
    monkeypatch.setattr(homecare_transcription, "ready", lambda db, **kwargs: False)
    assert codes(world.decide()) == ("transcription_not_ready",) * 5
    assert codes(world.running()) == (None, "transcription_not_ready", None, "transcription_not_ready", None)


@pytest.mark.parametrize("change, code", [
    (lambda w: set_switch(w.db, w.actor, audio.ENABLED_KEY, False), "disabled"),
    (lambda w: write(w.db, w.actor, "audio-consent.revoke", {
        "patient": w.patient, "expected_version": 1, "revoked_on": visits.site_today()}), "no_consent"),
    (lambda w: visits.update(
        w.db, REGISTRY, w.visit, {"staff_id": w.other}, actor=w.actor,
        expected_version=w.db.execute("SELECT version FROM visits WHERE visit_id=?", (w.visit,)).fetchone()[0]),
     "not_assigned"),
    (lambda w: write(w.db, w.actor, "audio-consent.record", {
        "patient": w.patient, "expected_version": 1,
        "values": {"explained_on": visits.site_today(), "recipient": "family", "recording": "agreed"}}),
     "audio_not_allowed"),
], ids=["recording_off", "consent_revoked", "reassigned", "consent_replaced"])
def test_losing_the_recording_permission_discards_every_live_result(world, change, code):
    world.audio_id = world.start()
    before = world.running().generation
    change(world)
    decision = world.running(generation=before)
    assert codes(decision) == (code,) * 5
    assert decision.generation is None and decision.speaker_generation is None


def test_a_restore_hold_stops_everything(world, monkeypatch):
    monkeypatch.setattr(audio, "restored", lambda db: True)
    assert codes(world.decide()) == ("restored",) * 5
    assert world.source.calls == 0


def test_other_staff_other_session_other_visit_and_meeting(world):
    world.audio_id = world.start()
    assert world.running(actor_context=session(world.other)).recording == "not_assigned"
    assert world.running(actor_context=session(world.actor, "b" * 32)).recording == "audio_not_allowed"
    assert world.running(actor_context=None).recording == "auth_required"
    with pytest.raises(ValueError, match="not_found"):
        world.decide(phase="respond", audio_id=world.audio_id, visit_id=new_visit(world.db, world.actor, world.patient, "11:00"))
    assert codes(world.decide(visit_id=None, meeting_id=1)) == ("meeting",) * 5


def test_a_stopped_or_idle_recording_has_ended(world):
    world.audio_id = world.start()
    assert world.running(now=time.time() + audio.IDLE_SECONDS + 5).recording == "recording_ended"
    write(world.db, world.actor, "audio.stop", {
        "visit": world.visit, "audio": world.audio_id, "last_seq": -1, "reason": "stopped"})
    assert world.running().recording == "recording_ended"


def test_the_generation_changes_with_each_input_it_is_made_from(world):
    world.audio_id = world.start()
    first = world.running().generation
    assert world.running(generation=first).live_preview is None

    # 切って入れ直すと再開は新しい世代
    set_switch(world.db, world.actor, policy.LIVE_PREVIEW_KEY, False)
    set_switch(world.db, world.actor, policy.LIVE_PREVIEW_KEY)
    decision = world.running(generation=first)
    assert codes(decision) == (None, None, "generation_changed", "generation_changed", "generation_changed")
    assert decision.generation != first
    assert world.running(config_digest="d" * 64).generation != decision.generation
    # 再起動は起動ごとの値が変わる
    assert world.running(instance="0" * 32).generation != decision.generation


@pytest.mark.parametrize("case", ["switches_off", "demo"])
def test_features_off_ask_for_no_approval_or_scope(world, case):
    if case == "switches_off":
        for key, _scopes, _abilities in policy.REQUIREMENTS.values():
            set_switch(world.db, world.actor, key, False)
    world.audio_id = world.start()
    decision = world.running(demo=case == "demo")
    expected = "off" if case == "switches_off" else "demo"
    assert codes(decision) == (None, "not_checked", expected, expected, expected)
    assert world.source.calls == 0


def test_a_ledger_without_the_new_settings_is_off(world):
    world.db.execute("DELETE FROM homecare_settings WHERE key IN (?,?,?)",
                     (policy.LIVE_PREVIEW_KEY, policy.PRECOMPUTE_KEY, policy.LIVE_SPEAKER_KEY))
    assert codes(world.decide()) == (None, None, "off", "off", "off")
    assert world.source.calls == 0
