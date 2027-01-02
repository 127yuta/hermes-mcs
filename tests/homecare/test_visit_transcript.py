"""訪問の会話の文字と、選んだ発言の音（#1421 #1422）: 文字は取消しの後も読め、音は聞ける録音の1つの発言の中だけ。

完全合成の台帳・合成の PCM・手で入れた合成の発言だけを使う。文字にする模型は動かさない。
"""
import base64
import contextlib
import sqlite3
import time
from types import SimpleNamespace

import pytest

import homecare_api
import homecare_audio as audio
import homecare_audio_retention as retention
import homecare_catalog
import homecare_links as links
import homecare_records as records
import homecare_transcription
import homecare_visits as visits
from homecare_store import Conflict, transaction

REGISTRY = homecare_catalog.registry(["pharmacy"])
TAG = "a" * 32
DAY = 86400
READY = homecare_transcription.ready  # 下の fixture が差し替えるので、本物を先に控える。


@pytest.fixture(autouse=True)
def transcription_ready(monkeypatch):
    monkeypatch.setattr(homecare_transcription, "ready", lambda db, **kwargs: True)


def session(actor):
    return {"staff_id": actor, "resident": True, "auth_method": "session", "session_tag": TAG}


@pytest.fixture
def world(db):
    actor = records.create(db, "staff", {"name": "合成 職員", "qualifications": ["pharmacy.pharmacist"]},
                           actor=None, registry=REGISTRY)["staff_id"]
    patients = []
    for name, room in (("合成 花子", 11), ("合成 太郎", 12)):
        patient = records.create(db, "patient", {"name": name, "phone": "0"}, actor=actor, registry=REGISTRY)["patient_id"]
        links.link(db, patient, room, actor=actor)
        patients.append(patient)
    db.execute("INSERT INTO homecare_settings(key,module,value_json,updated_by,updated_at,created_at)"
               " VALUES('core.audio.recording_enabled','core','true',?,1,1)", (actor,))
    for patient in patients:
        homecare_api.write(db, "audio-consent.record", {
            "actor": actor, "patient": patient, "expected_version": 0,
            "values": {"explained_on": visits.site_today(), "recipient": "self", "recording": "agreed"}},
            registry=REGISTRY, allowed=None)
    return db, actor, patients


def new_visit(db, actor, patient):
    return visits.create(db, REGISTRY, {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit",
                                        "visit_date": visits.site_today(), "start_time": "09:00", "status": "planned"},
                         actor=actor)["visit_id"]


def recorded(db, actor, visit, seconds=3, *, statements=((0, 16000, "合成の会話"),), now=None, gap=False):
    """A sealed recording of ``seconds`` of synthetic sound (sample i has the value i % 256 in its low byte), turned
    into the given statements by hand."""
    now = time.time() if now is None else now
    shown = audio.status(db, visit, actor_context=session(actor), now=now)
    with transaction(db):
        segment = audio.start_tx(db, visit, actor=actor, actor_context=session(actor),
                                 expected_version=shown["visit_version"], consent_id=shown["consent_id"], now=now)
        for second in range(seconds):
            data = bytes((i // 2) % 256 if i % 2 == 0 else 0 for i in range(second * 32000, (second + 1) * 32000))
            audio.piece_tx(db, visit, segment["audio_id"], second, base64.b64encode(data).decode(),
                           actor=actor, actor_context=session(actor), now=now + seconds)
        audio.stop_tx(db, visit, segment["audio_id"], seconds - 1, actor=actor, actor_context=session(actor),
                      reason="interrupted" if gap else "stopped", now=now + seconds)
    audio_id = segment["audio_id"]
    db.execute("INSERT INTO visit_transcripts(audio_id,audio_version,model_digest,state,segment_count,created_at,"
               "updated_at) VALUES(?,1,?,?,?,1,1)",
               (audio_id, "0" * 64, "ready" if statements else "silent", len(statements)))
    db.executemany("INSERT INTO visit_transcript_segments(audio_id,n,start_sample,end_sample,text) VALUES(?,?,?,?,?)",
                   [(audio_id, n, start, end, text) for n, (start, end, text) in enumerate(statements)])
    return audio_id


def read(db, route, params, *, actor=None, allowed=None):
    return homecare_api.read(db, route, {key: str(value) for key, value in params.items()}, registry=REGISTRY,
                             allowed=allowed, actor_context=session(actor) if actor else None)


def clip(db, actor, patient, visit, audio_id, segment=0, offset=0, version=1, **kwargs):
    return read(db, "audio-clip", {"patient": patient, "visit": visit, "audio": audio_id, "version": version,
                                   "segment": segment, "offset": offset}, actor=actor, **kwargs)


def test_the_text_and_the_sound_of_one_statement(world):
    db, actor, (patient, _other) = world
    visit = new_visit(db, actor, patient)
    audio_id = recorded(db, actor, visit, statements=((8000, 24000, "合成の会話"),))
    listed = read(db, "transcript", {"patient": patient, "visit": visit}, actor=actor)
    assert set(listed) == {"visit_id", "patient_id", "recordings"}
    [item] = listed["recordings"]
    assert (item["audio_id"], item["version"], item["state"], item["segment_count"], item["playable"],
            item["has_gap"]) == (audio_id, 1, "ready", 1, True, False)
    page = read(db, "transcript-segments", {"patient": patient, "visit": visit, "audio": audio_id, "version": 1},
                actor=actor)
    assert page == {"items": [{"n": 0, "start_sample": 8000, "end_sample": 24000, "text": "合成の会話"}], "next": None}
    sound = clip(db, actor, patient, visit, audio_id)
    assert (sound["start_sample"], sound["end_sample"], sound["next_offset"], sound["sample_rate"]) == (
        8000, 24000, None, 16000)
    data = base64.b64decode(sound["pcm"])
    assert len(data) == 16000 * 2 and data[:2] == bytes((8000 % 256, 0))


def test_a_clip_never_goes_past_ten_seconds_or_its_statement(world):
    db, actor, (patient, _other) = world
    visit = new_visit(db, actor, patient)
    audio_id = recorded(db, actor, visit, seconds=12, statements=((0, 12 * 16000, "合成の長い話"),))
    first = clip(db, actor, patient, visit, audio_id)
    assert (first["start_sample"], first["end_sample"], first["next_offset"]) == (0, 160000, 160000)
    rest = clip(db, actor, patient, visit, audio_id, offset=first["next_offset"])
    assert (rest["start_sample"], rest["end_sample"], rest["next_offset"]) == (160000, 192000, None)
    for offset in (12 * 16000, 99 * 16000):
        with pytest.raises(ValueError, match="not_found"):
            clip(db, actor, patient, visit, audio_id, offset=offset)
    with pytest.raises(ValueError, match="not_found"):
        clip(db, actor, patient, visit, audio_id, segment=1)  # no such statement
    with pytest.raises(records.InvalidFields):
        clip(db, actor, patient, visit, audio_id, offset=-1)


def listens(db):
    return [dict(row) for row in db.execute(
        "SELECT actor_staff_id,kind,entity_id,before_json,after_json FROM audit_events WHERE kind='audio.listen'")]


def test_hearing_a_recording_is_recorded_once_an_hour_with_who_and_which_only(world, monkeypatch):
    db, actor, (patient, _other) = world
    visit = new_visit(db, actor, patient)
    audio_id = recorded(db, actor, visit, seconds=12, statements=((0, 12 * 16000, "合成の長い話"),))
    params = {"patient": patient, "visit": visit, "audio": audio_id, "version": 1, "segment": 0}
    read(db, "audio-clip", {**params, "offset": 0}, actor=actor)
    assert listens(db) == [{"actor_staff_id": actor, "kind": "audio.listen", "entity_id": audio_id, "before_json": None,
                            "after_json": f'{{"patient_id": {patient}, "visit_id": {visit}}}'}]
    # The rest of that statement and another play within the hour are not counted again; the screen says nothing.
    read(db, "audio-clip", {**params, "offset": 160000}, actor=actor)
    read(db, "audio-clip", {**params, "offset": 0}, actor=actor)
    assert len(listens(db)) == 1
    # Past the hour it is recorded once more. The text, the position and the length are never kept.
    import homecare_transcript_routes as routes
    later = time.time() + routes.LISTEN_WINDOW + 1
    monkeypatch.setattr(time, "time", lambda: later)  # the clock of the read and of the audit row alike
    read(db, "audio-clip", {**params, "offset": 0}, actor=actor)
    assert len(listens(db)) == 2
    assert all("合成" not in row["after_json"] and "sample" not in row["after_json"] for row in listens(db))
    assert homecare_api.homecare_history.kind_label("audio.listen") == "訪問の会話の音を聞いた記録"
    # The administrator's audit list (and its CSV, which writes the same summary) names the patient from the ledger;
    # the row itself keeps only the ids.
    db.execute("UPDATE staff SET admin=1 WHERE staff_id=?", (actor,))
    listed = homecare_api.read(db, "audit-log", {"actor": str(actor), "kind": "audio.listen"}, registry=REGISTRY,
                               allowed=None)["items"]
    name = db.execute("SELECT name FROM patients WHERE patient_id=?", (patient,)).fetchone()["name"]
    assert [item["summary"] for item in listed] == [f"患者: {name} ／ 訪問ID: {visit}"] * 2
    assert {item["kind_label"] for item in listed} == {"訪問の会話の音を聞いた記録"}
    assert all(name not in row["after_json"] for row in listens(db))


def test_sound_whose_listen_cannot_be_recorded_is_never_returned(world, monkeypatch):
    db, actor, (patient, _other) = world
    visit = new_visit(db, actor, patient)
    audio_id = recorded(db, actor, visit, statements=((0, 16000, "合成の会話"),))
    import homecare_transcript_routes as routes

    def refuse(*_args):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(routes, "audit", refuse)
    with pytest.raises(sqlite3.OperationalError):
        clip(db, actor, patient, visit, audio_id)
    monkeypatch.undo()
    # The sound stops being playable between the read and the record: refused under the write lock, nothing kept.
    after_read = []
    snapshot, playable = routes.read_snapshot, audio.playable

    @contextlib.contextmanager
    def then_gone(db_):
        with snapshot(db_):
            yield db_
        after_read.append(True)
    monkeypatch.setattr(routes, "read_snapshot", then_gone)
    monkeypatch.setattr(audio, "playable", lambda db_, row, **kw: not after_read and playable(db_, row, **kw))
    with pytest.raises(ValueError, match="not_found"):
        clip(db, actor, patient, visit, audio_id)
    assert listens(db) == []


@pytest.mark.parametrize("revoked", [False, True])
def test_a_listen_rechecks_consent_and_concurrent_listens_after_reading(world, monkeypatch, revoked):
    import homecare_transcript_routes as routes
    db, actor, (patient, _) = world
    visit = new_visit(db, actor, patient)
    key = recorded(db, actor, visit)
    params = (db, actor, patient, visit, key)
    if revoked:
        clip(*params)  # The next read is within the recorded hour.
    snapshot = routes.read_snapshot

    @contextlib.contextmanager
    def between(db):
        with snapshot(db):
            yield db
        monkeypatch.setattr(routes, "read_snapshot", snapshot)
        if revoked:
            homecare_api.write(db, "audio-consent.revoke", {"actor": actor, "patient": patient,
                               "expected_version": 1, "revoked_on": visits.site_today()}, registry=REGISTRY, allowed=None)
        else:
            clip(*params)  # A second request commits its listen before this one takes the lock.

    monkeypatch.setattr(routes, "read_snapshot", between)
    if revoked:
        with pytest.raises(ValueError, match="not_found"):
            clip(*params)
    else:
        assert clip(*params)["pcm"]
    assert len(listens(db)) == 1


def test_another_visit_or_patient_cannot_reach_a_recording(world):
    db, actor, (patient, other) = world
    visit, elsewhere = new_visit(db, actor, patient), new_visit(db, actor, other)
    audio_id = recorded(db, actor, visit)
    for params in ({"patient": other, "visit": visit}, {"patient": patient, "visit": elsewhere}):
        with pytest.raises(ValueError, match="not_found"):
            read(db, "transcript", params, actor=actor)
    with pytest.raises(ValueError, match="not_found"):
        clip(db, actor, other, elsewhere, audio_id)
    with pytest.raises(ValueError, match="not_found"):
        read(db, "transcript-segments", {"patient": other, "visit": elsewhere, "audio": audio_id, "version": 1}, actor=actor)
    # A restricted launch is refused before anything is looked up.
    with pytest.raises(ValueError, match="project_not_allowed"):
        clip(db, actor, patient, visit, audio_id, allowed={12})


def test_only_a_signed_in_staff_member_reads_the_text_and_hears_the_sound(world):
    db, actor, (patient, _other) = world
    visit = new_visit(db, actor, patient)
    audio_id = recorded(db, actor, visit)
    # The text is shown only to a signed-in staff member too (owner, 2026-12-24): a launch without a sign-in gets neither.
    with pytest.raises(ValueError, match="auth_required"):
        read(db, "transcript", {"patient": patient, "visit": visit})
    with pytest.raises(ValueError, match="auth_required"):
        read(db, "transcript-segments", {"patient": patient, "visit": visit, "audio": audio_id, "version": 1})
    with pytest.raises(ValueError, match="auth_required"):
        clip(db, None, patient, visit, audio_id)
    # A visit with nothing recorded answers an empty list, so such a launch shows nothing for it.
    assert read(db, "transcript", {"patient": patient, "visit": new_visit(db, actor, patient)})["recordings"] == []
    # Not only the visit's staff member: anyone signed in may listen.
    other = records.create(db, "staff", {"name": "合成 二郎"}, actor=actor, registry=REGISTRY)["staff_id"]
    assert clip(db, other, patient, visit, audio_id)["start_sample"] == 0


def test_after_the_consent_is_taken_back_the_text_stays_and_the_sound_is_gone(world):
    db, actor, (patient, _other) = world
    visit = new_visit(db, actor, patient)
    audio_id = recorded(db, actor, visit)
    homecare_api.write(db, "audio-consent.revoke", {"actor": actor, "patient": patient, "expected_version": 1,
                                                    "revoked_on": visits.site_today()}, registry=REGISTRY, allowed=None)
    [item] = read(db, "transcript", {"patient": patient, "visit": visit}, actor=actor)["recordings"]
    assert (item["state"], item["playable"], item["segment_count"]) == ("ready", False, 1)
    assert read(db, "transcript-segments", {"patient": patient, "visit": visit, "audio": audio_id,
                                            "version": 1}, actor=actor)["items"][0]["text"] == "合成の会話"
    with pytest.raises(ValueError, match="not_found"):
        clip(db, actor, patient, visit, audio_id)


def test_after_the_keeping_period_the_text_stays_and_the_sound_is_gone(world):
    db, actor, (patient, _other) = world
    visit = new_visit(db, actor, patient)
    audio_id = recorded(db, actor, visit, now=time.time() - 31 * DAY)
    retention.purge(db)
    [item] = read(db, "transcript", {"patient": patient, "visit": visit}, actor=actor)["recordings"]
    assert (item["state"], item["playable"]) == ("ready", False)
    with pytest.raises(ValueError, match="not_found"):
        clip(db, actor, patient, visit, audio_id)


def test_a_recording_with_neither_text_nor_sound_is_not_listed(world):
    db, actor, (patient, _other) = world
    visit = new_visit(db, actor, patient)
    audio_id = recorded(db, actor, visit)
    db.execute("DELETE FROM visit_transcript_segments WHERE audio_id=?", (audio_id,))
    db.execute("UPDATE visit_transcripts SET state='failed',segment_count=0 WHERE audio_id=?", (audio_id,))
    [item] = read(db, "transcript", {"patient": patient, "visit": visit}, actor=actor)["recordings"]
    assert (item["state"], item["message"]) == ("failed", homecare_transcription.FAILURE)
    homecare_api.write(db, "audio.refuse", {"actor": actor, "visit": visit}, registry=REGISTRY, allowed=None)
    assert read(db, "transcript", {"patient": patient, "visit": visit}, actor=actor)["recordings"] == []


def test_a_gap_and_silence_are_said_as_they_are(world):
    db, actor, (patient, _other) = world
    visit = new_visit(db, actor, patient)
    recorded(db, actor, visit, gap=True)
    recorded(db, actor, visit, statements=())
    states = [(item["state"], item["has_gap"]) for item in
              read(db, "transcript", {"patient": patient, "visit": visit}, actor=actor)["recordings"]]
    assert states == [("ready", True), ("silent", False)]


def test_more_than_a_hundred_statements_come_in_pages(world):
    db, actor, (patient, _other) = world
    visit = new_visit(db, actor, patient)
    statements = tuple((n * 100, n * 100 + 50, f"合成の発言{n}") for n in range(230))
    audio_id = recorded(db, actor, visit, statements=statements)
    copied = []

    class CountedRow(sqlite3.Row):
        def keys(self):
            names = super().keys()
            if "n" in names:  # dict(row) for a statement
                copied.append(self["n"])
            return names

    db.row_factory = CountedRow
    seen, after = [], None
    while True:
        params = {"patient": patient, "visit": visit, "audio": audio_id, "version": 1}
        if after is not None:
            params["after"] = after
        copied.clear()
        page = read(db, "transcript-segments", params, actor=actor, allowed={11})
        assert isinstance(page, dict) and len(page["items"]) <= 100
        assert copied == list(range(len(seen), min(len(seen) + 101, len(statements))))
        seen += [item["n"] for item in page["items"]]
        after = page["next"]
        if after is None:
            break
    assert seen == list(range(230))
    # A version that is no longer current reads as not found.
    with pytest.raises(ValueError, match="not_found"):
        read(db, "transcript-segments", {"patient": patient, "visit": visit, "audio": audio_id, "version": 2},
             actor=actor)


def test_a_page_still_checks_later_statements_in_read_order(world):
    db, actor, (patient, _) = world
    visit = new_visit(db, actor, patient)
    audio_id = recorded(db, actor, visit, statements=[(n, n + 1, "合成の発言") for n in range(104)])
    params = {"patient": patient, "visit": visit, "audio": audio_id, "version": 1}

    def page():
        return read(db, "transcript-segments", params, actor=actor)

    # TEXT sorts after the integers, beyond the first page and its lookahead row.
    db.execute("UPDATE visit_transcript_segments SET n='bad' WHERE audio_id=? AND n=102", (audio_id,))
    with pytest.raises(TypeError):
        page()
    db.execute("UPDATE visit_transcripts SET segment_count=105 WHERE audio_id=?", (audio_id,))
    with pytest.raises(ValueError, match="invalid_fields"):
        page()
    db.execute("UPDATE visit_transcript_segments SET n='later',text=CAST(x'ff' AS TEXT) WHERE audio_id=? AND n=103",
               (audio_id,))
    with pytest.raises(sqlite3.OperationalError) as _held:
        page()
    # The failed read releases the cursor even while its traceback is retained.
    assert db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0
    db.execute("UPDATE visit_transcript_segments SET n=102 WHERE audio_id=? AND n='bad'", (audio_id,))
    db.execute("UPDATE visit_transcript_segments SET n=103,text='合成の発言' WHERE audio_id=? AND n='later'", (audio_id,))
    db.execute("UPDATE visit_transcripts SET segment_count=104 WHERE audio_id=?", (audio_id,))
    recovered = page()
    assert isinstance(recovered, dict) and recovered["next"] == 99


@pytest.mark.parametrize("failed", [False, True])
def test_stopping_an_already_closed_recording_never_queues_text(world, monkeypatch, failed):
    db, actor, (patient, _) = world
    visit = new_visit(db, actor, patient)
    key = recorded(db, actor, visit, statements=())
    if failed:
        db.execute("UPDATE visit_transcripts SET state='failed' WHERE audio_id=?", (key,))
    else:
        db.execute("DELETE FROM visit_transcripts WHERE audio_id=?", (key,))
    monkeypatch.setattr(homecare_transcription, "_eligible", lambda *args: ({"version": 2}, {"engine": "0" * 64}))
    before = homecare_transcription.status(db, visit)
    for context in ({"auth_method": "none"}, session(actor)):
        answer = homecare_api.write(db, "audio.stop", {"actor": actor, "visit": visit, "audio": key,
                                    "last_seq": 2, "reason": "stopped"}, registry=REGISTRY, allowed=None,
                                    actor_context=context)
        assert answer["segment"]["state"] == "sealed"
        assert homecare_transcription.status(db, visit) == before


def test_a_failed_text_is_asked_for_again_once(world, monkeypatch):
    db, actor, (patient, _other) = world
    visit = new_visit(db, actor, patient)
    audio_id = recorded(db, actor, visit)
    db.execute("DELETE FROM visit_transcript_segments WHERE audio_id=?", (audio_id,))
    db.execute("UPDATE visit_transcripts SET state='failed',segment_count=0 WHERE audio_id=?", (audio_id,))
    monkeypatch.setattr(homecare_transcription, "_eligible",
                        lambda db, audio_id, root: (db.execute("SELECT * FROM visit_audio WHERE audio_id=?",
                                                               (audio_id,)).fetchone(), {"engine": "0" * 64}))
    assert read(db, "transcript", {"patient": patient, "visit": visit}, actor=actor)["recordings"][0]["retryable"] is True
    body = {"actor": actor, "visit": visit, "audio": audio_id}

    def ask(version, context=session(actor), **more):
        return homecare_api.write(db, "audio.transcribe", {**body, "expected_version": version, **more},
                                  registry=REGISTRY, allowed=None, actor_context=context)

    with pytest.raises(Conflict, match="version_conflict"):
        ask(2)
    # As reading the text: only the signed-in staff member, and only as that member.
    other = records.create(db, "staff", {"name": "合成 別職員", "qualifications": ["pharmacy.pharmacist"]},
                           actor=actor, registry=REGISTRY)["staff_id"]  # the first staff member is the administrator
    for context, more in ((None, {}), ({"staff_id": actor, "resident": True}, {}), (session(other), {})):
        with pytest.raises(ValueError, match="auth_required"):
            ask(1, context, **more)
    with pytest.raises(ValueError, match="auth_required"):
        ask(1, session(actor), actor=other)
    assert tuple(db.execute("SELECT state,version FROM visit_transcripts WHERE audio_id=?", (audio_id,)).fetchone()) == (
        "failed", 1), "a refused ask changes nothing"
    assert ask(1) == {"audio_id": audio_id, "queued": True}
    assert tuple(db.execute("SELECT state,version FROM visit_transcripts WHERE audio_id=?", (audio_id,)).fetchone()) == (
        "queued", 2)
    # Only a failed one: a queued text is not asked for again.
    with pytest.raises(Conflict, match="audio_not_allowed"):
        ask(2)


def test_a_visit_needs_a_configuration_usable_for_this_patient_before_recording(world, monkeypatch):
    db, actor, (patient, _) = world
    visit = new_visit(db, actor, patient)
    db.execute("INSERT INTO homecare_settings(key,module,value_json,updated_by,updated_at,created_at)"
               " VALUES('core.audio.transcription_enabled','core','true',?,1,1)", (actor,))
    pipeline = homecare_transcription._pipeline_v2()
    monkeypatch.setattr(homecare_transcription, "ready", READY)
    monkeypatch.setattr(homecare_transcription, "_v2_selected", lambda _root: True)
    monkeypatch.setattr(homecare_transcription.engine, "approved", lambda _root: {"engine": "a" * 64})
    active = SimpleNamespace(diarizer_mode="fluidaudio_diarizer")
    monkeypatch.setattr(pipeline, "resolve_active_config", lambda *_a, **_kw: (active, None))
    monkeypatch.setattr(pipeline, "find_approved_fallback_none", lambda *_a, **_kw: None)
    shown = audio.status(db, visit, actor_context=session(actor))
    assert shown["blocked"] == "transcription_not_ready" and not shown["can_start"]

    def start():
        with transaction(db):
            return audio.start_tx(db, visit, actor=actor, actor_context=session(actor),
                                  expected_version=shown["visit_version"], consent_id=shown["consent_id"])

    with pytest.raises(Conflict, match="audio_not_allowed"):
        start()
    assert not db.execute("SELECT 1 FROM visit_audio WHERE visit_id=?", (visit,)).fetchone()
    fallback = SimpleNamespace(diarizer_mode="none")
    monkeypatch.setattr(pipeline, "find_approved_fallback_none", lambda *_a, **_kw: (fallback, None))
    assert audio.status(db, visit, actor_context=session(actor))["can_start"]
    assert start()["state"] == "recording"


def test_a_visit_the_new_way_refuses_is_not_sent_to_the_old_way(world, monkeypatch):
    db, actor, (patient, _) = world
    db.execute("INSERT INTO homecare_settings(key,module,value_json,updated_by,updated_at,created_at)"
               " VALUES('core.audio.transcription_enabled','core','true',?,1,1)", (actor,))
    visit = new_visit(db, actor, patient)
    key = recorded(db, actor, visit, statements=())
    db.execute("DELETE FROM visit_transcripts WHERE audio_id=?", (key,))
    v2 = homecare_transcription._pipeline_v2()
    monkeypatch.setattr(homecare_transcription.engine, "approved", lambda _root: {"engine": "a" * 64, "model": "b" * 64})
    monkeypatch.setattr(v2, "enqueue_v2", lambda *args, **kwargs: False)
    monkeypatch.setattr(v2, "retryable_v2", lambda *args, **kwargs: False)
    on = [True]
    monkeypatch.setattr(v2, "ready_v2", lambda *args, **kwargs: on[0])

    def current():
        row = read(db, "transcript", {"patient": patient, "visit": visit}, actor=actor)["recordings"][0]
        return row["retryable"], row["blocked_reason"]

    def request():
        return homecare_api.write(db, "audio.transcribe", {"actor": actor, "visit": visit, "audio": key,
                                                           "expected_version": None},
                                  registry=REGISTRY, allowed=None, actor_context=session(actor))

    assert current() == (False, "transcription_needs_diarization")
    with pytest.raises(Conflict, match="transcription_needs_diarization"):
        request()
    assert db.execute("SELECT count(*) FROM visit_transcripts").fetchone()[0] == 0
    assert "transcription_needs_diarization" in homecare_api.ERRORS
    # 録音そのものを使えないときは、話者分離を理由にしない。
    db.execute("UPDATE homecare_settings SET value_json='false',version=version+1 WHERE key='core.audio.transcription_enabled'")
    assert current() == (False, "")
    # 新しい方式を使っていない導入先は、これまでどおり旧方式で受け付ける。
    db.execute("UPDATE homecare_settings SET value_json='true',version=version+1 WHERE key='core.audio.transcription_enabled'")
    on[0] = False
    assert current() == (True, "")
    # 新しい方式を選んだまま使えないだけなら、旧方式へ回さず、その理由を返す。
    selected = [True]
    monkeypatch.setattr(homecare_transcription, "_v2_selected", lambda _root: selected[0])
    assert current() == (False, "transcription_config_unusable")
    with pytest.raises(Conflict, match="transcription_config_unusable"):
        request()
    assert db.execute("SELECT count(*) FROM visit_transcripts").fetchone()[0] == 0
    assert "transcription_config_unusable" in homecare_api.ERRORS
    # 録音の開始条件も同じ。会議の録音は、これまでどおり旧方式で文字にする。
    assert READY(db) is False
    assert READY(db, meeting=True) is True
    selected[0] = False
    assert READY(db) is True
    assert request()["queued"]


@pytest.mark.parametrize("reason,selected", [("no_active_approval", False), ("active_pointer_invalid", True), ("active_config_mismatch", True)])
def test_a_broken_choice_of_the_new_way_is_still_a_choice(tmp_path, monkeypatch, reason, selected):
    import homecare_audio_approval
    monkeypatch.setattr(homecare_audio_approval, "check_v2_readiness", lambda _root: SimpleNamespace(reason=reason))
    assert homecare_transcription._v2_selected(tmp_path) is selected


def test_first_request_checks_readiness_and_requires_an_explicit_absent_version(world, monkeypatch):
    db, actor, (patient, _) = world
    visit = new_visit(db, actor, patient)
    key = recorded(db, actor, visit, statements=())
    db.execute("DELETE FROM visit_transcripts WHERE audio_id=?", (key,))

    def current():
        return read(db, "transcript", {"patient": patient, "visit": visit}, actor=actor)["recordings"][0]

    def request(**params):
        return homecare_api.write(db, "audio.transcribe", dict(actor=actor, visit=visit, audio=key, **params),
                                  registry=REGISTRY, allowed=None, actor_context=session(actor))

    assert current()["state"] == "unprocessed" and not current()["retryable"]
    with pytest.raises(Conflict, match="audio_not_allowed"):
        request(expected_version=None)
    monkeypatch.setattr(homecare_transcription, "_eligible", lambda *args: ({"version": 1}, {"engine": "0" * 64}))
    assert current()["retryable"] and current()["version"] is None
    with pytest.raises(Conflict, match="version_conflict"):
        request()
    assert request(expected_version=None)["queued"]
    assert current()["state"] == "queued" and not current()["retryable"]
    with pytest.raises(Conflict, match="version_conflict"):
        request(expected_version=None)
    db.execute("UPDATE visit_transcripts SET state='offsite_excluded' WHERE audio_id=?", (key,))
    assert current()["state"] == "offsite_excluded" and not current()["retryable"]
    with pytest.raises(Conflict, match="audio_not_allowed"):
        request(expected_version=1)
