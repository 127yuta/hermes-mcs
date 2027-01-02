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
import homecare_modules
import homecare_records as records
import homecare_store
import homecare_testkit
import homecare_transcription
import homecare_visits as visits
from homecare_store import Conflict, transaction

REGISTRY = homecare_catalog.registry(["pharmacy"])
TAG = "a" * 32
ALL = ("live_preview", "precompute", "live_speaker")
OK = (None, None, None, None, None)
REAL_READY = homecare_transcription.ready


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
                             visit_id=world.visit, explained=world.source.explained, config_digest="c" * 64)
    assert codes(decision) == (None, None, "not_approved", "not_approved", "not_approved")


@pytest.mark.parametrize("change, expected", [
    # 先行処理と仮話者は仮字幕の上で動くので、仮字幕を切ると3つとも不可になる
    (lambda w: set_switch(w.db, w.actor, policy.LIVE_PREVIEW_KEY, False), (None, "not_checked", "off", "off", "off")),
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
    fresh = new_visit(world.db, world.actor, world.patient, "11:00")
    assert codes(world.decide(visit_id=fresh, actor_context=session(world.actor, "b" * 32))) == (
        "transcription_not_ready",) * 5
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


def sql(db, statement, *values):
    db.execute(statement, values)


@pytest.mark.parametrize("change, code", [
    (lambda w: refuse(w), "refused"),
    (lambda w: write(w.db, w.actor, "audio-consent.record", {
        "patient": w.patient, "expected_version": 1,
        "values": {"explained_on": visits.site_today(), "recipient": "self", "recording": "declined"}}), "no_consent"),
    (lambda w: sql(w.db, "UPDATE visits SET status='done' WHERE visit_id=?", w.visit), "visit_closed"),
    (lambda w: sql(w.db, "UPDATE visits SET status='cancelled' WHERE visit_id=?", w.visit), "visit_closed"),
    (lambda w: sql(w.db, "UPDATE visits SET visit_date='2020-01-01' WHERE visit_id=?", w.visit), "not_today"),
    (lambda w: sql(w.db, "UPDATE visits SET staff_id=NULL WHERE visit_id=?", w.visit), "unassigned"),
], ids=["refused", "declined", "done", "cancelled", "another_day", "unassigned"])
def test_a_visit_that_may_not_be_started(world, change, code):
    change(world)
    assert codes(world.decide()) == (code,) * 5
    assert world.source.calls == 0


def refuse(world):
    with transaction(world.db):
        audio.refuse_tx(world.db, world.visit, actor=world.actor)


def test_a_patient_without_any_consent(world):
    other = records.create(world.db, "patient", {"name": "合成 太郎", "phone": "0"}, actor=world.actor,
                           registry=REGISTRY)["patient_id"]
    links.link(world.db, other, 12, actor=world.actor)
    assert world.decide(visit_id=new_visit(world.db, world.actor, other, "11:00")).recording == "no_consent"


def test_the_start_reports_what_the_intake_would_refuse(world):
    world.audio_id = world.start()
    assert world.decide().recording == "audio_not_allowed"
    second = new_visit(world.db, world.actor, world.patient, "11:00")
    assert world.decide(visit_id=second).recording == "audio_busy"
    # 途切れた録音は、開始を妨げない
    assert world.decide(now=time.time() + audio.IDLE_SECONDS + 5).recording is None
    with pytest.raises(Conflict, match="audio_not_allowed"):
        world.start()
    sql(world.db, "UPDATE visit_audio SET state='sealed',samples=? WHERE audio_id=?",
        audio.VISIT_MAX_SAMPLES, world.audio_id)
    assert world.decide().recording == "audio_too_long"
    assert not world.db.in_transaction


def test_an_expired_recording_has_ended(world):
    world.audio_id = world.start()
    sql(world.db, "UPDATE visit_audio SET delete_after=1 WHERE audio_id=?", world.audio_id)
    assert world.running().recording == "recording_ended"


@pytest.mark.parametrize("column", ["revoked_at", "expires_at", "idle_deadline"])
def test_an_ended_sign_in_is_asked_to_sign_in_before_anything_else(world, column):
    world.audio_id = world.start()
    ids = {}
    for index, actor in enumerate((world.actor, world.other)):
        ids[actor] = world.db.execute(
            "INSERT INTO staff_sessions(session_hash,staff_id,tailscale_login,created_at,expires_at) "
            "VALUES(?,?,'synthetic@example.invalid',1,?)", (str(index) * 64, actor, time.time() + 3600)).lastrowid

    def context(actor):
        return {**session(actor), "session_id": ids[actor]}

    assert world.running(phase="infer", actor_context=context(world.actor)).recording is None
    sql(world.db, f"UPDATE staff_sessions SET {column}=1")
    for actor in (world.actor, world.other):
        assert world.running(phase="infer", actor_context=context(actor)).recording == "auth_required"


@pytest.mark.parametrize("change", [
    lambda w: sql(w.db, "UPDATE visits SET version=version+1 WHERE visit_id=?", w.visit),
    lambda w: sql(w.db, "DELETE FROM staff_qualifications WHERE staff_id=?", w.actor),
    # 職種を外して戻すと、職種は同じでも職員の版が進む
    lambda w: sql(w.db, "UPDATE staff SET version=version+2 WHERE staff_id=?", w.actor),
    lambda w: sql(w.db, "UPDATE homecare_settings SET version=version+2 WHERE key=?", audio.ENABLED_KEY),
    lambda w: sql(w.db, "UPDATE homecare_settings SET version=version+2 WHERE key=?",
                  diarization.DIARIZATION_ENABLED_KEY),
], ids=["visit_version", "qualifications", "staff_version", "recording_switch", "diarization_switch"])
def test_a_changed_input_makes_a_new_generation(world, change):
    world.audio_id = world.start()
    before = world.running().generation
    change(world)
    decision = world.running(generation=before)
    assert decision.generation != before and decision.live_preview == "generation_changed"


def test_a_new_diarization_consent_discards_only_the_speaker_results(world):
    world.audio_id = world.start()
    first = world.running()
    revoke_diarization(world)
    with transaction(world.db):
        diarization.record_tx(world.db, world.patient, {
            "explained_on": visits.site_today(), "explanation_version": "v1", "recipient": "self",
            "decision": "agreed"}, expected_version=2, actor=world.actor)
    decision = world.running(generation=first.generation, speaker_generation=first.speaker_generation)
    assert codes(decision) == (None, None, None, None, "generation_changed")
    assert decision.speaker_generation not in (None, first.speaker_generation)


@pytest.mark.parametrize("digest", [None, "", "c" * 63, "z" * 64])
def test_without_a_configuration_identity_nothing_live_is_approved(world, digest):
    decision = world.decide(config_digest=digest)
    assert codes(decision) == (None, None, "not_approved", "not_approved", "not_approved")


@pytest.mark.parametrize("arguments", [
    {"instance": ""}, {"instance": 1}, {"phase": "respond", "audio_id": True}, {"phase": "respond", "audio_id": "1"},
    {"phase": "respond"}, {"audio_id": 1}, {"generation": "a"}, {"speaker_generation": "a"}, {"phase": "later"},
])
def test_malformed_arguments_are_refused(world, arguments):
    with pytest.raises(ValueError, match="bad_request"):
        world.decide(**arguments)


def test_the_callers_readiness_is_used_without_reading_the_configuration_again(world, monkeypatch):
    def unread(db, **kwargs):
        raise AssertionError("configuration read again")

    monkeypatch.setattr(homecare_transcription, "ready", unread)
    assert codes(world.decide(transcription_ready=True)) == OK
    assert codes(world.decide(transcription_ready=False)) == ("transcription_not_ready",) * 5


def test_a_sign_in_that_expires_during_the_readiness_check_is_refused(world, monkeypatch):
    clock = [time.time()]
    session_id = world.db.execute(
        "INSERT INTO staff_sessions(session_hash,staff_id,tailscale_login,created_at,expires_at) "
        "VALUES(?,?,'synthetic@example.invalid',1,?)", ("e" * 64, world.actor, clock[0] + 10)).lastrowid

    def slow_ready(db, **kwargs):
        clock[0] += 60
        return True

    monkeypatch.setattr(policy.time, "time", lambda: clock[0])
    monkeypatch.setattr(homecare_transcription, "ready", slow_ready)
    context = {**session(world.actor), "session_id": session_id}
    assert codes(world.decide(actor_context=context)) == ("auth_required",) * 5


def test_inside_a_transaction_the_caller_must_bring_the_readiness(world, monkeypatch):
    def unread(db, **kwargs):
        raise AssertionError("configuration read while a transaction is open")

    world.audio_id = world.start()
    second = new_visit(world.db, world.actor, world.patient, "11:00")
    fresh = {"visit_id": second, "actor_context": session(world.actor, "b" * 32)}
    monkeypatch.setattr(homecare_transcription, "ready", unread)
    with transaction(world.db):
        assert codes(world.decide(transcription_ready=True, **fresh)) == OK
        assert codes(world.running(transcription_ready=True)) == OK
        for call in (lambda: world.decide(**fresh), world.running):
            with pytest.raises(ValueError, match="bad_request"):
                call()


def test_without_a_sign_in_nothing_about_the_target_is_told(world):
    for arguments in ({"visit_id": 999}, {"phase": "respond", "audio_id": 999}):
        assert world.decide(actor_context=None, **arguments).recording == "auth_required"


def test_transcription_turned_off_refuses_a_start(world, monkeypatch):
    monkeypatch.setattr(homecare_transcription, "ready", REAL_READY)
    set_switch(world.db, world.actor, homecare_transcription.ENABLED, False)
    assert codes(world.decide()) == ("transcription_not_ready",) * 5


@pytest.mark.parametrize("separation", [False, True], ids=["separation_off", "separation_on"])
def test_a_ledger_without_diarization_or_meetings_still_decides(tmp_path, separation):
    core = homecare_testkit.through(homecare_modules.CORE, "delivered_documents", tmp_path / "core_0085")
    db = homecare_store.connect(tmp_path / "legacy.db", (core, *REGISTRY.modules[1:]))
    try:
        actor = records.create(db, "staff", {"name": "合成 職員", "qualifications": ["pharmacy.pharmacist"]},
                               actor=None, registry=REGISTRY)["staff_id"]
        patient = records.create(db, "patient", {"name": "合成 花子", "phone": "0"}, actor=actor,
                                 registry=REGISTRY)["patient_id"]
        links.link(db, patient, 11, actor=actor)
        visit = new_visit(db, actor, patient)
        for key in (audio.ENABLED_KEY, policy.LIVE_PREVIEW_KEY, policy.LIVE_SPEAKER_KEY):
            set_switch(db, actor, key)
        # 有効にした組は、分離の同意表が無い分岐を通る
        set_switch(db, actor, diarization.DIARIZATION_ENABLED_KEY, separation)
        consent_id = write(db, actor, "audio-consent.record", {
            "patient": patient, "expected_version": 0,
            "values": {"explained_on": visits.site_today(), "recipient": "self", "recording": "agreed"}},
        )["record"]["consent_id"]
        values = {"demo": False, "actor_context": session(actor), "visit_id": visit}
        assert codes(policy.decide(db, phase="start", **values)) == (None, None, "scope_unknown", "off", "no_diarization")
        audio_id = write(db, actor, "audio.start", {
            "visit": visit, "expected_visit_version": 1, "consent_id": consent_id})["segment"]["audio_id"]
        decision = policy.decide(db, phase="respond", audio_id=audio_id, **values)
        assert codes(decision) == (None, "not_checked", "scope_unknown", "off", "no_diarization") and decision.generation
    finally:
        db.close()
