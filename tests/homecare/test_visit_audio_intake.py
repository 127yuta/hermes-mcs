"""訪問の録音の受け口（#1421 の範囲2・3）: 録ってよい時だけ受け、届いた順に1つのファイルへ足す。

完全合成の台帳と、0 で埋めた合成の PCM だけを使う。実際の音声・マイク・文字起こしは使わない。
"""
import base64
import os
import shutil
import stat
import time
from types import SimpleNamespace

import pytest

import homecare_api
import homecare_audio as audio
import homecare_catalog
import homecare_files
import homecare_links as links
import homecare_records as records
import homecare_sessions
import homecare_transcription
import homecare_visits as visits
import local_chat_homecare
from homecare_store import Conflict, transaction

REGISTRY = homecare_catalog.registry(["pharmacy"])
TAG = "a" * 32


@pytest.fixture(autouse=True)
def transcription_ready(monkeypatch):
    """The text of a recording is made on this Mac; no model is loaded here, so its readiness is stood in for."""
    monkeypatch.setattr(homecare_transcription, "ready", lambda db, **kwargs: True)


@pytest.fixture
def world(db):
    actor = records.create(db, "staff", {"name": "合成 職員", "qualifications": ["pharmacy.pharmacist"]},
                           actor=None, registry=REGISTRY)["staff_id"]
    other = records.create(db, "staff", {"name": "合成 二郎", "qualifications": ["pharmacy.pharmacist"]},
                           actor=actor, registry=REGISTRY)["staff_id"]
    patient = records.create(db, "patient", {"name": "合成 花子", "phone": "0"}, actor=actor,
                             registry=REGISTRY)["patient_id"]
    links.link(db, patient, 11, actor=actor)
    visit = visits.create(db, REGISTRY, {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit",
                                         "visit_date": visits.site_today(), "start_time": "09:00",
                                         "status": "planned"}, actor=actor)["visit_id"]
    return db, actor, other, patient, visit


def enable(db, actor, value="true"):
    db.execute("INSERT INTO homecare_settings(key,module,value_json,updated_by,updated_at,created_at)"
               " VALUES('core.audio.recording_enabled','core',?,?,1,1)", (value, actor))


def agree(db, actor, patient, recording="agreed", expected=0):
    return homecare_api.write(db, "audio-consent.record", {
        "actor": actor, "patient": patient, "expected_version": expected,
        "values": {"explained_on": visits.site_today(), "recipient": "family", "recording": recording}},
        registry=REGISTRY, allowed=None)["record"]


def session(actor, tag=TAG):
    return {"staff_id": actor, "resident": True, "auth_method": "session", "session_tag": tag}


def write(db, actor, op, body, *, context="session", allowed=None):
    return homecare_api.write(db, op, {"actor": actor, **body}, registry=REGISTRY, allowed=allowed,
                              actor_context=session(actor) if context == "session" else context)


def status(db, visit, allowed=None, *, actor=None):
    return homecare_api.read(db, "audio-status", {"visit": str(visit)}, registry=REGISTRY, allowed=allowed,
                             actor_context=session(actor) if actor is not None else None)


def pcm(samples, fill=0):
    return base64.b64encode(bytes([fill]) * (samples * 2)).decode()


@pytest.fixture
def ready(world):
    db, actor, other, patient, visit = world
    enable(db, actor)
    agree(db, actor, patient)
    return world


def shown_versions(db, visit):
    """The visit and consent the screen shows, sent back with a start."""
    row = db.execute("SELECT version,patient_id FROM visits WHERE visit_id=?", (visit,)).fetchone()
    holder = db.execute("SELECT consent_id FROM audio_consents WHERE patient_id=? ORDER BY version DESC LIMIT 1",
                        (row["patient_id"],)).fetchone()
    return row["version"], holder["consent_id"] if holder else None


def start(db, actor, visit, *, context="session"):
    version, consent_id = shown_versions(db, visit)
    return write(db, actor, "audio.start", {"visit": visit, "expected_visit_version": version,
                                            "consent_id": consent_id}, context=context)["segment"]


def begin(db, actor, visit, now):
    version, consent_id = shown_versions(db, visit)
    return audio.start_tx(db, visit, actor=actor, actor_context=session(actor), expected_version=version,
                          consent_id=consent_id, now=now)


def piece(db, actor, visit, audio_id, seq, data, *, context="session"):
    return write(db, actor, "audio.piece", {"visit": visit, "audio": audio_id, "seq": seq, "pcm": data},
                 context=context)


def stop(db, actor, visit, audio_id, last_seq, reason="stopped"):
    return write(db, actor, "audio.stop", {"visit": visit, "audio": audio_id, "last_seq": last_seq, "reason": reason})["segment"]


def sounds(db):
    """音声のファイルの名前。台帳の行数を控えた印（.ledger-mark）は音声ではないので数えない。"""
    root = audio.root_for(db)
    return [name for name in sorted(os.listdir(root)) if name != ".ledger-mark"] if root.exists() else []


def state(db, audio_id):
    return tuple(db.execute("SELECT state,has_gap FROM visit_audio WHERE audio_id=?", (audio_id,)).fetchone())


def test_recording_is_off_by_default_and_refused_while_off(world):
    db, actor, _other, patient, visit = world
    agree(db, actor, patient)
    answer = status(db, visit)
    assert (answer["recording_enabled"], answer["blocked"], answer["can_start"]) == (False, "disabled", False)
    with pytest.raises(ValueError, match="module_disabled"):
        start(db, actor, visit)
    assert sounds(db) == []


@pytest.mark.parametrize("decision", [None, "declined"])
def test_a_patient_without_an_agreed_consent_is_never_recorded(world, decision):
    db, actor, _other, patient, visit = world
    enable(db, actor)
    if decision:
        agree(db, actor, patient, recording=decision)
    assert (status(db, visit)["blocked"], status(db, visit)["can_start"]) == ("no_consent", False)
    with pytest.raises(Conflict, match="audio_not_allowed"):
        start(db, actor, visit)
    assert db.execute("SELECT count(*) FROM visit_audio").fetchone()[0] == 0


def test_pieces_are_stored_in_order_in_a_private_file_outside_the_patient_files(ready):
    db, actor, _other, _patient, visit = ready
    assert status(db, visit, actor=actor)["can_start"] is True
    segment = start(db, actor, visit)
    assert "storage_key" not in segment and segment["state"] == "recording"
    assert piece(db, actor, visit, segment["audio_id"], 0, pcm(16000, 1))["next_seq"] == 1
    assert piece(db, actor, visit, segment["audio_id"], 1, pcm(800, 2)) == {
        "audio_id": segment["audio_id"], "next_seq": 2, "seconds": 1}
    stopped = stop(db, actor, visit, segment["audio_id"], 1)
    assert (stopped["state"], stopped["has_gap"], stopped["samples"]) == ("sealed", False, 16800)
    root = audio.root_for(db)
    assert stat.S_IMODE(root.stat().st_mode) == 0o700
    [name] = sounds(db)
    assert len(name) == 32 and stat.S_IMODE((root / name).stat().st_mode) == 0o600
    assert (root / name).read_bytes() == b"\x01" * 32000 + b"\x02" * 1600
    assert not homecare_files.root_for(db).exists()
    # 監査に保存の名前も中身も写さない
    texts = " ".join(row[0] or "" for row in db.execute("SELECT after_json FROM audit_events WHERE kind LIKE 'audio.%'"))
    assert name not in texts and "pcm" not in texts
    assert [row["kind"] for row in db.execute("SELECT kind FROM audit_events WHERE kind LIKE 'audio.%' ORDER BY event_id")
            ] == ["audio.start", "audio.stop"]


def test_the_same_last_piece_sent_again_is_not_stored_twice(ready):
    db, actor, _other, _patient, visit = ready
    segment = start(db, actor, visit)
    first = piece(db, actor, visit, segment["audio_id"], 0, pcm(100, 3))
    assert piece(db, actor, visit, segment["audio_id"], 0, pcm(100, 3)) == first
    with pytest.raises(Conflict, match="audio_out_of_order"):
        piece(db, actor, visit, segment["audio_id"], 0, pcm(100, 4))  # same number, different content
    # The segment is closed with a gap (committed before the refusal), so nothing more is added to it.
    assert state(db, segment["audio_id"]) == ("interrupted", 1)
    with pytest.raises(Conflict, match="audio_out_of_order"):
        piece(db, actor, visit, segment["audio_id"], 1, pcm(100, 4))
    [name] = sounds(db)
    assert (audio.root_for(db) / name).read_bytes() == b"\x03" * 200


def test_a_skipped_piece_closes_the_segment_with_a_gap(ready):
    db, actor, _other, _patient, visit = ready
    segment = start(db, actor, visit)
    piece(db, actor, visit, segment["audio_id"], 0, pcm(100))
    with pytest.raises(Conflict, match="audio_out_of_order"):
        piece(db, actor, visit, segment["audio_id"], 2, pcm(100))
    assert state(db, segment["audio_id"]) == ("interrupted", 1)
    # Even the right last number afterwards does not make it whole.
    assert stop(db, actor, visit, segment["audio_id"], 0)["has_gap"] is True


@pytest.mark.parametrize("data, error", [
    ("AAE", records.InvalidFields),            # not Base64
    (base64.b64encode(b"\x00").decode(), records.InvalidFields),  # half a sample
    ("", records.InvalidFields),
    (None, records.InvalidFields),
    (pcm(16001), ValueError),                  # more than one second
])
def test_a_malformed_piece_is_refused_without_writing(ready, data, error):
    db, actor, _other, _patient, visit = ready
    segment = start(db, actor, visit)
    with pytest.raises(error):
        piece(db, actor, visit, segment["audio_id"], 0, data)
    assert status(db, visit)["live"]["samples"] == 0


def test_recording_needs_a_signed_in_session_of_the_same_staff_member(ready):
    db, actor, other, _patient, visit = ready
    with pytest.raises(ValueError, match="auth_required"):
        write(db, actor, "audio.start", {"visit": visit}, context=None)
    with pytest.raises(ValueError, match="auth_required"):
        write(db, actor, "audio.start", {"visit": visit}, context=session(other))
    segment = start(db, actor, visit)
    with pytest.raises(Conflict, match="audio_not_allowed"):
        piece(db, other, visit, segment["audio_id"], 0, pcm(10), context=session(other))
    # The same staff member on another device (another sign-in) cannot add to it either.
    with pytest.raises(Conflict, match="audio_not_allowed"):
        piece(db, actor, visit, segment["audio_id"], 0, pcm(10), context=session(actor, "b" * 32))
    # Neither ends somebody else's recording.
    assert state(db, segment["audio_id"]) == ("recording", 0)
    assert piece(db, actor, visit, segment["audio_id"], 0, pcm(10))["next_seq"] == 1

def test_one_sign_in_records_one_visit_at_a_time(ready):
    db, actor, _other, patient, visit = ready
    second = visits.create(db, REGISTRY, {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit",
                                          "visit_date": visits.site_today(), "start_time": "11:00",
                                          "status": "planned"}, actor=actor)["visit_id"]
    now = time.time()
    with transaction(db):
        first = begin(db, actor, visit, now)
    with pytest.raises(Conflict, match="audio_busy"):
        with transaction(db):
            begin(db, actor, second, now + 1)
    # The first is never cut to make room: it still takes pieces.
    assert state(db, first["audio_id"]) == ("recording", 0)
    # Another sign-in of the same person (another device) is not held by it.
    with transaction(db):
        audio.start_tx(db, second, actor=actor, actor_context=session(actor, "b" * 32),
                       expected_version=shown_versions(db, second)[0], consent_id=shown_versions(db, second)[1],
                       now=now + 1)
    # Once the first has gone silent for IDLE_SECONDS it is closed with a gap, and this device may start again.
    third = visits.create(db, REGISTRY, {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit",
                                         "visit_date": visits.site_today(), "start_time": "13:00",
                                         "status": "planned"}, actor=actor)["visit_id"]
    with transaction(db):
        begin(db, actor, third, now + audio.IDLE_SECONDS + 2)
    assert state(db, first["audio_id"])[0] == "interrupted"


def test_the_status_says_whether_this_caller_may_record_before_the_microphone_is_asked_for(ready):
    db, actor, _other, _patient, visit = ready
    shown = status(db, visit, actor=actor)
    assert (shown["blocked"], shown["caller_blocked"], shown["can_start"], shown["consent_agreed"]) == (
        None, None, True, True)
    # A launch without a sign-in may read the state but is never offered a start.
    shown = status(db, visit)
    assert (shown["blocked"], shown["caller_blocked"], shown["can_start"]) == (None, "auth_required", False)
    db.execute("UPDATE staff SET active=0 WHERE staff_id=?", (actor,))
    shown = status(db, visit, actor=actor)
    assert (shown["caller_blocked"], shown["can_start"]) == ("actor_required", False)
    with pytest.raises(ValueError, match="actor_required"):
        start(db, actor, visit)


@pytest.mark.parametrize("assigned, reason", [(None, "unassigned"), ("other", "not_assigned")])
def test_only_the_assigned_staff_member_is_offered_a_start(ready, assigned, reason):
    db, actor, other, _patient, visit = ready
    db.execute("UPDATE visits SET staff_id=? WHERE visit_id=?", (other if assigned else None, visit))
    shown = status(db, visit, actor=actor)
    assert (shown["caller_blocked"], shown["can_start"]) == (reason, False)
    with pytest.raises(Conflict, match="audio_not_allowed"):
        start(db, actor, visit)


def test_no_start_while_the_text_cannot_be_made(ready, monkeypatch):
    db, actor, _other, _patient, visit = ready
    monkeypatch.setattr(homecare_transcription, "ready", lambda db, **kwargs: False)
    assert (status(db, visit, actor=actor)["blocked"], status(db, visit, actor=actor)["can_start"]) == (
        "transcription_not_ready", False)
    with pytest.raises(Conflict, match="audio_not_allowed"):
        start(db, actor, visit)


def test_a_start_from_a_screen_showing_an_older_visit_or_consent_is_refused(ready):
    db, actor, _other, patient, visit = ready
    version, consent_id = shown_versions(db, visit)
    for body in ({"expected_visit_version": version - 1, "consent_id": consent_id},
                 {"expected_visit_version": version, "consent_id": consent_id + 1},
                 {"expected_visit_version": None, "consent_id": consent_id}):
        with pytest.raises(Conflict, match="version_conflict"):
            write(db, actor, "audio.start", {"visit": visit, **body})
    assert db.execute("SELECT count(*) FROM visit_audio").fetchone()[0] == 0
    segment = start(db, actor, visit)
    row = db.execute("SELECT visit_date,session_tag FROM visit_audio WHERE audio_id=?", (segment["audio_id"],)).fetchone()
    assert tuple(row) == (visits.site_today(), TAG)

def test_only_one_device_records_a_visit_at_a_time(ready):
    db, actor, _other, _patient, visit = ready
    start(db, actor, visit)
    with pytest.raises(Conflict, match="audio_not_allowed"):
        start(db, actor, visit, context=session(actor, "b" * 32))


def test_a_silent_connection_closes_the_segment_with_a_gap(ready):
    db, actor, _other, _patient, visit = ready
    with transaction(db):
        segment = begin(db, actor, visit, 1000.0)
        audio.piece_tx(db, visit, segment["audio_id"], 0, pcm(100), actor=actor, actor_context=session(actor),
                       now=1001.0)
    with transaction(db):
        assert audio.piece_tx(db, visit, segment["audio_id"], 1, pcm(100), actor=actor, actor_context=session(actor),
                              now=1001.0 + audio.IDLE_SECONDS + 1) == {"closed": "audio_out_of_order"}
    shown = audio.status(db, visit, now=1001.0 + audio.IDLE_SECONDS + 1)
    assert shown["live"] is None and shown["segments"][0]["state"] == "interrupted"
    assert shown["segments"][0]["has_gap"] is True
    # 続きは新しい区間で録り、前の区間は欠けたまま閉じる
    with transaction(db):
        again = begin(db, actor, visit, 1100.0)
    rows = db.execute("SELECT state,has_gap FROM visit_audio ORDER BY audio_id").fetchall()
    assert [tuple(row) for row in rows] == [("interrupted", 1), ("recording", 0)]
    assert again["audio_id"] != segment["audio_id"]


def test_a_device_cannot_send_more_sound_than_time_allows(ready):
    db, actor, _other, _patient, visit = ready
    with transaction(db):
        segment = begin(db, actor, visit, 1000.0)
    seq = 0
    with transaction(db):
        for seq in range(audio.CLOCK_SLACK_SECONDS + 1):
            audio.piece_tx(db, visit, segment["audio_id"], seq, pcm(16000), actor=actor,
                           actor_context=session(actor), now=1001.0)
    with transaction(db):
        assert audio.piece_tx(db, visit, segment["audio_id"], seq + 1, pcm(16000), actor=actor,
                              actor_context=session(actor), now=1001.0) == {"closed": "audio_out_of_order"}
    assert state(db, segment["audio_id"]) == ("interrupted", 1)


def test_a_visit_keeps_its_total_length_limit(ready, monkeypatch):
    db, actor, _other, _patient, visit = ready
    monkeypatch.setattr(audio, "VISIT_MAX_SAMPLES", 150)
    segment = start(db, actor, visit)
    piece(db, actor, visit, segment["audio_id"], 0, pcm(100))
    with pytest.raises(Conflict, match="audio_too_long"):
        piece(db, actor, visit, segment["audio_id"], 1, pcm(100))
    assert state(db, segment["audio_id"]) == ("interrupted", 1)
    monkeypatch.setattr(audio, "VISIT_MAX_SAMPLES", 100)
    assert status(db, visit)["blocked"] == "too_long"
    with pytest.raises(Conflict, match="audio_too_long"):
        start(db, actor, visit)


def test_a_full_disk_stops_before_writing(ready, monkeypatch):
    db, actor, _other, _patient, visit = ready
    segment = start(db, actor, visit)
    monkeypatch.setattr(homecare_files, "enough_free", lambda *args, **kwargs: False)
    with pytest.raises(ValueError, match="disk_full"):
        piece(db, actor, visit, segment["audio_id"], 0, pcm(10))
    assert status(db, visit)["live"]["samples"] == 0


def test_a_link_in_place_of_the_audio_directory_is_refused(ready, tmp_path):
    db, actor, _other, _patient, visit = ready
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    shutil.rmtree(audio.root_for(db))  # 同意を記録したときに作られている
    audio.root_for(db).symlink_to(elsewhere)
    # A folder that cannot be read safely reads as a ledger that may have gone back: recording is off, the start is
    # refused as switched off, and nothing is written through the link.
    assert audio.restored(db) and not audio.recording_enabled(db)
    with pytest.raises(ValueError, match="module_disabled"):
        start(db, actor, visit)
    assert os.listdir(elsewhere) == []


def test_a_stop_is_always_allowed_and_a_missing_last_piece_leaves_a_gap(ready):
    db, actor, _other, patient, visit = ready
    segment = start(db, actor, visit)
    piece(db, actor, visit, segment["audio_id"], 0, pcm(10))
    db.execute("UPDATE homecare_settings SET value_json='false' WHERE key='core.audio.recording_enabled'")
    with pytest.raises(Conflict, match="audio_not_allowed"):
        piece(db, actor, visit, segment["audio_id"], 1, pcm(10))
    stopped = stop(db, actor, visit, segment["audio_id"], 1)
    assert (stopped["state"], stopped["has_gap"]) == ("interrupted", True)
    # 2回目の停止は何も変えずに同じ状態を返す
    assert stop(db, actor, visit, segment["audio_id"], 1) == stopped


@pytest.mark.parametrize("reason, whole", [("stopped", True), ("closed", True), ("interrupted", False)])
def test_only_a_person_stopping_or_closing_the_row_ends_a_segment_whole(ready, reason, whole):
    db, actor, _other, _patient, visit = ready
    segment = start(db, actor, visit)
    piece(db, actor, visit, segment["audio_id"], 0, pcm(10))
    stopped = stop(db, actor, visit, segment["audio_id"], 0, reason)
    assert (stopped["state"], stopped["has_gap"]) == (("sealed", False) if whole else ("interrupted", True))
    assert status(db, visit)["segments"][0]["has_gap"] is not whole


def test_a_stop_without_a_known_reason_is_refused(ready):
    db, actor, _other, _patient, visit = ready
    segment = start(db, actor, visit)
    with pytest.raises(records.InvalidFields):
        stop(db, actor, visit, segment["audio_id"], -1, "away")
    assert state(db, segment["audio_id"]) == ("recording", 0)


@pytest.mark.parametrize("change", ["cancelled", "done"])
def test_a_visit_that_ended_or_was_cancelled_takes_no_more_pieces(ready, change):
    db, actor, _other, _patient, visit = ready
    segment = start(db, actor, visit)
    db.execute("UPDATE visits SET status=? WHERE visit_id=?", (change, visit))
    with pytest.raises(Conflict, match="audio_not_allowed"):
        piece(db, actor, visit, segment["audio_id"], 0, pcm(10))
    assert status(db, visit)["blocked"] == "visit_closed"
    assert state(db, segment["audio_id"]) == ("interrupted", 1)


def test_cancelling_the_visit_closes_its_recording_in_the_same_write_and_undoing_it_does_not_reopen_it(ready):
    db, actor, _other, _patient, visit = ready
    segment = start(db, actor, visit)
    piece(db, actor, visit, segment["audio_id"], 0, pcm(10))
    version = db.execute("SELECT version FROM visits WHERE visit_id=?", (visit,)).fetchone()[0]
    visits.update(db, REGISTRY, visit, {"status": "cancelled"}, expected_version=version, actor=actor)
    assert state(db, segment["audio_id"]) == ("interrupted", 1)
    assert sounds(db)  # the sound is kept for its period
    visits.update(db, REGISTRY, visit, {"status": "planned"}, expected_version=version + 1, actor=actor)
    with pytest.raises(Conflict, match="audio_out_of_order"):
        piece(db, actor, visit, segment["audio_id"], 1, pcm(10))


def test_a_visit_moved_to_another_day_or_staff_takes_no_more_pieces(ready):
    db, actor, other, _patient, visit = ready
    segment = start(db, actor, visit)
    db.execute("UPDATE visits SET staff_id=? WHERE visit_id=?", (other, visit))
    with pytest.raises(Conflict, match="audio_not_allowed"):
        piece(db, actor, visit, segment["audio_id"], 0, pcm(10))
    assert state(db, segment["audio_id"]) == ("interrupted", 1)


def test_a_visit_on_another_day_cannot_start(ready):
    db, actor, _other, patient, _visit = ready
    other_day = visits.create(db, REGISTRY, {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit",
                                             "visit_date": "2026-01-05", "start_time": "09:00", "status": "planned"},
                              actor=actor)["visit_id"]
    assert status(db, other_day)["blocked"] == "not_today"
    with pytest.raises(Conflict, match="audio_not_allowed"):
        start(db, actor, other_day)


def test_a_refused_visit_is_never_recorded_again(ready):
    db, actor, _other, _patient, visit = ready
    segment = start(db, actor, visit)
    assert write(db, actor, "audio.refuse", {"visit": visit}, context=None) == {
        "visit_id": visit, "refused": True, "deleted_segments": 1, "pending_segments": 0}
    assert status(db, visit)["blocked"] == "refused"
    for attempt in (lambda: start(db, actor, visit), lambda: piece(db, actor, visit, segment["audio_id"], 0, pcm(10))):
        with pytest.raises(Conflict, match="audio_not_allowed"):
            attempt()
    # 押し直しても記録は1つのまま
    write(db, actor, "audio.refuse", {"visit": visit}, context=None)
    assert db.execute("SELECT count(*) FROM visit_audio_refusals").fetchone()[0] == 1


def test_a_new_consent_generation_does_not_continue_an_old_segment(ready):
    db, actor, _other, patient, visit = ready
    segment = start(db, actor, visit)
    agree(db, actor, patient, expected=1)  # recorded again, so the segment's consent is no longer the latest
    with pytest.raises(Conflict, match="audio_not_allowed"):
        piece(db, actor, visit, segment["audio_id"], 0, pcm(10))


def test_a_restricted_launch_cannot_reach_a_visit_outside_it(ready):
    db, actor, _other, _patient, visit = ready
    assert status(db, visit, {11})["visit_id"] == visit
    for op in ("audio.start", "audio.stop", "audio.refuse"):
        with pytest.raises(ValueError, match="project_not_allowed"):
            write(db, actor, op, {"visit": visit, "audio": 1, "last_seq": 0, "reason": "stopped"}, allowed={12})
    with pytest.raises(ValueError, match="project_not_allowed"):
        status(db, visit, {12})
    assert db.execute("SELECT count(*) FROM visit_audio").fetchone()[0] == 0


@pytest.mark.parametrize("by_other_staff", [False, True])
def test_a_stop_from_another_sign_in_keeps_a_gap(ready, by_other_staff):
    db, actor, other, _patient, visit = ready
    stopper = other if by_other_staff else actor
    segment = start(db, actor, visit)
    piece(db, actor, visit, segment["audio_id"], 0, pcm(100))
    answer = write(db, stopper, "audio.stop", {"visit": visit, "audio": segment["audio_id"], "last_seq": 0,
                                               "reason": "stopped"}, context=session(stopper, tag="b" * 32))
    assert (answer["segment"]["state"], answer["segment"]["has_gap"]) == ("interrupted", True)


def test_closing_cuts_a_tail_no_piece_was_counted_for(ready):
    db, actor, _other, _patient, visit = ready
    segment = start(db, actor, visit)
    piece(db, actor, visit, segment["audio_id"], 0, pcm(100))
    key = db.execute("SELECT storage_key FROM visit_audio WHERE audio_id=?", (segment["audio_id"],)).fetchone()[0]
    with open(audio.root_for(db) / key, "ab") as handle:  # a write whose transaction never committed
        handle.write(b"\x01" * 40)
    stop(db, actor, visit, segment["audio_id"], 0)
    row = db.execute("SELECT * FROM visit_audio WHERE audio_id=?", (segment["audio_id"],)).fetchone()
    assert os.stat(audio.root_for(db) / key).st_size == 200
    assert len(audio.read_samples(db, row, 0, 100)) == 200


@pytest.mark.parametrize("context", [None, {"auth_method": "none"}])
def test_a_stop_whose_sign_in_cannot_be_checked_keeps_a_gap(ready, context):
    db, actor, _other, _patient, visit = ready
    segment = start(db, actor, visit)
    piece(db, actor, visit, segment["audio_id"], 0, pcm(100))
    with transaction(db):
        stopped = audio.stop_tx(db, visit, segment["audio_id"], 0, actor=actor, actor_context=context,
                                reason="stopped")
    assert (stopped["state"], stopped["has_gap"]) == ("interrupted", True)


def test_a_stop_closes_even_when_the_tail_cannot_be_cut(ready, monkeypatch):
    db, actor, _other, _patient, visit = ready
    segment = start(db, actor, visit)
    piece(db, actor, visit, segment["audio_id"], 0, pcm(100))

    def broken(db, row):
        raise OSError("synthetic")

    monkeypatch.setattr(audio, "trim_tail", broken)
    assert stop(db, actor, visit, segment["audio_id"], 0)["state"] == "sealed"


def _stored_session(db, actor, *, idle_deadline):
    return db.execute(
        "INSERT INTO staff_sessions(session_hash,staff_id,tailscale_login,created_at,expires_at,idle_deadline) "
        "VALUES(?,?,'synthetic@example.invalid',1,?,?)",
        ("e" * 64, actor, time.time() + 3600, idle_deadline)).lastrowid


def test_an_idle_sign_in_is_refused_at_the_time_of_the_transaction(ready):
    db, actor, _other, _patient, visit = ready
    context = {**session(actor), "session_id": _stored_session(db, actor, idle_deadline=1000.0)}
    version, consent_id = shown_versions(db, visit)
    with pytest.raises(ValueError, match="auth_required"), transaction(db):
        audio.start_tx(db, visit, actor=actor, actor_context=context, expected_version=version,
                       consent_id=consent_id, now=1000.0)
    with transaction(db):  # 壁時計では切れた後でも、取引の時刻では有効
        assert audio.start_tx(db, visit, actor=actor, actor_context=context, expected_version=version,
                              consent_id=consent_id, now=999.0)["state"] == "recording"


def test_the_server_passes_the_sign_in_number_on_to_the_check(ready):
    db, actor, _other, _patient, visit = ready
    server = SimpleNamespace(homecare=db.execute("PRAGMA database_list").fetchone()["file"],
                             homecare_registry=REGISTRY, allowed=None, tailnet_host="synthetic", snapshot=None)

    def blocked(session_id):
        return local_chat_homecare.answer(server, "GET", "audio-status", f"visit={visit}", session_member=actor,
                                          session_id=session_id)["caller_blocked"]

    assert blocked(999999) == "auth_required"
    assert blocked(_stored_session(db, actor, idle_deadline=time.time() + 600)) is None


def test_the_request_handler_hands_over_the_sign_in_number(monkeypatch):
    seen = {}

    def answer(*args, **kwargs):
        seen.update(kwargs)
        raise ValueError("bad_request")

    monkeypatch.setattr(local_chat_homecare, "answer", answer)
    monkeypatch.setattr(local_chat_homecare, "_failed", lambda *args: None)
    monkeypatch.setattr(local_chat_homecare, "session_cookie", lambda header: "synthetic")
    monkeypatch.setattr(homecare_sessions, "recording_tag", lambda raw: TAG)
    handler = SimpleNamespace(server=SimpleNamespace(allowed=None, tailnet_host="synthetic"),
                              user={"staff_id": 1, "session_id": 7}, _cookie_header=lambda: "",
                              _json=lambda *args: None)
    local_chat_homecare.handle(handler, "GET", "audio-status", "visit=1")
    assert (seen["session_member"], seen["session_id"]) == (1, 7)
