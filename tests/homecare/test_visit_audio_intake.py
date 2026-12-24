"""訪問の録音の受け口（#1421 の範囲2・3）: 録ってよい時だけ受け、届いた順に1つのファイルへ足す。

完全合成の台帳と、0 で埋めた合成の PCM だけを使う。実際の音声・マイク・文字起こしは使わない。
"""
import base64
import os
import stat

import pytest

import homecare_api
import homecare_audio as audio
import homecare_catalog
import homecare_files
import homecare_links as links
import homecare_records as records
import homecare_store
import homecare_visits as visits
from homecare_store import Conflict, transaction

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def world(tmp_path):
    db = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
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
    yield db, actor, other, patient, visit
    db.close()


def enable(db, actor, value="true"):
    db.execute("INSERT INTO homecare_settings(key,module,value_json,updated_by,updated_at,created_at)"
               " VALUES('core.audio.recording_enabled','core',?,?,1,1)", (value, actor))


def agree(db, actor, patient, recording="agreed", expected=0):
    return homecare_api.write(db, "audio-consent.record", {
        "actor": actor, "patient": patient, "expected_version": expected,
        "values": {"explained_on": visits.site_today(), "recipient": "family", "recording": recording}},
        registry=REGISTRY, allowed=None)["record"]


def session(actor):
    return {"staff_id": actor, "resident": True, "auth_method": "session"}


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


def start(db, actor, visit):
    return write(db, actor, "audio.start", {"visit": visit})["segment"]


def piece(db, actor, visit, audio_id, seq, data):
    return write(db, actor, "audio.piece", {"visit": visit, "audio": audio_id, "seq": seq, "pcm": data})


def test_recording_is_off_by_default_and_refused_while_off(world):
    db, actor, _other, patient, visit = world
    agree(db, actor, patient)
    answer = status(db, visit)
    assert (answer["recording_enabled"], answer["blocked"], answer["can_start"]) == (False, "disabled", False)
    with pytest.raises(ValueError, match="module_disabled"):
        start(db, actor, visit)
    assert not audio.root_for(db).exists()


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
    stopped = write(db, actor, "audio.stop", {"visit": visit, "audio": segment["audio_id"], "last_seq": 1})["segment"]
    assert (stopped["state"], stopped["has_gap"], stopped["samples"]) == ("sealed", False, 16800)
    root = audio.root_for(db)
    assert stat.S_IMODE(root.stat().st_mode) == 0o700
    [name] = os.listdir(root)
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
    with pytest.raises(Conflict, match="audio_out_of_order"):
        piece(db, actor, visit, segment["audio_id"], 2, pcm(100, 4))  # a skipped piece
    [name] = os.listdir(audio.root_for(db))
    assert (audio.root_for(db) / name).read_bytes() == b"\x03" * 200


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
        piece(db, other, visit, segment["audio_id"], 0, pcm(10))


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


def test_only_one_device_records_a_visit_at_a_time(ready):
    db, actor, other, _patient, visit = ready
    start(db, actor, visit)
    with pytest.raises(Conflict, match="audio_not_allowed"):
        start(db, other, visit)


def test_a_silent_connection_closes_the_segment_with_a_gap(ready):
    db, actor, _other, _patient, visit = ready
    with transaction(db):
        segment = audio.start_tx(db, visit, actor=actor, actor_context=session(actor), now=1000.0)
        audio.piece_tx(db, visit, segment["audio_id"], 0, pcm(100), actor=actor, actor_context=session(actor),
                       now=1001.0)
    with transaction(db), pytest.raises(Conflict, match="audio_out_of_order"):
        audio.piece_tx(db, visit, segment["audio_id"], 1, pcm(100), actor=actor, actor_context=session(actor),
                       now=1001.0 + audio.IDLE_SECONDS + 1)
    shown = audio.status(db, visit, now=1001.0 + audio.IDLE_SECONDS + 1)
    assert shown["live"] is None and shown["segments"][0]["state"] == "interrupted"
    assert shown["segments"][0]["has_gap"] is True
    # 続きは新しい区間で録り、前の区間は欠けたまま閉じる
    with transaction(db):
        again = audio.start_tx(db, visit, actor=actor, actor_context=session(actor), now=1100.0)
    rows = db.execute("SELECT state,has_gap FROM visit_audio ORDER BY audio_id").fetchall()
    assert [tuple(row) for row in rows] == [("interrupted", 1), ("recording", 0)]
    assert again["audio_id"] != segment["audio_id"]


def test_a_device_cannot_send_more_sound_than_time_allows(ready):
    db, actor, _other, _patient, visit = ready
    with transaction(db):
        segment = audio.start_tx(db, visit, actor=actor, actor_context=session(actor), now=1000.0)
    seq = 0
    with transaction(db):
        for seq in range(audio.CLOCK_SLACK_SECONDS + 1):
            audio.piece_tx(db, visit, segment["audio_id"], seq, pcm(16000), actor=actor,
                           actor_context=session(actor), now=1001.0)
    with transaction(db), pytest.raises(Conflict, match="audio_out_of_order"):
        audio.piece_tx(db, visit, segment["audio_id"], seq + 1, pcm(16000), actor=actor,
                       actor_context=session(actor), now=1001.0)


def test_a_visit_keeps_its_total_length_limit(ready, monkeypatch):
    db, actor, _other, _patient, visit = ready
    monkeypatch.setattr(audio, "VISIT_MAX_SAMPLES", 150)
    segment = start(db, actor, visit)
    piece(db, actor, visit, segment["audio_id"], 0, pcm(100))
    with pytest.raises(Conflict, match="audio_too_long"):
        piece(db, actor, visit, segment["audio_id"], 1, pcm(100))
    write(db, actor, "audio.stop", {"visit": visit, "audio": segment["audio_id"], "last_seq": 0})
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
    audio.root_for(db).symlink_to(elsewhere)
    with pytest.raises(OSError):
        start(db, actor, visit)
    assert os.listdir(elsewhere) == []


def test_a_stop_is_always_allowed_and_a_missing_last_piece_leaves_a_gap(ready):
    db, actor, _other, patient, visit = ready
    segment = start(db, actor, visit)
    piece(db, actor, visit, segment["audio_id"], 0, pcm(10))
    db.execute("UPDATE homecare_settings SET value_json='false' WHERE key='core.audio.recording_enabled'")
    with pytest.raises(Conflict, match="audio_not_allowed"):
        piece(db, actor, visit, segment["audio_id"], 1, pcm(10))
    stopped = write(db, actor, "audio.stop", {"visit": visit, "audio": segment["audio_id"], "last_seq": 1},
                    context=None)["segment"]
    assert (stopped["state"], stopped["has_gap"]) == ("interrupted", True)
    # 2回目の停止は何も変えずに同じ状態を返す
    assert write(db, actor, "audio.stop", {"visit": visit, "audio": segment["audio_id"], "last_seq": 1},
                 context=None)["segment"] == stopped


@pytest.mark.parametrize("change", ["cancelled", "done"])
def test_a_visit_that_ended_or_was_cancelled_takes_no_more_pieces(ready, change):
    db, actor, _other, _patient, visit = ready
    segment = start(db, actor, visit)
    db.execute("UPDATE visits SET status=? WHERE visit_id=?", (change, visit))
    with pytest.raises(Conflict, match="audio_not_allowed"):
        piece(db, actor, visit, segment["audio_id"], 0, pcm(10))
    assert status(db, visit)["blocked"] == "visit_closed"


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
    assert write(db, actor, "audio.refuse", {"visit": visit}, context=None) == {"visit_id": visit, "refused": True}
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
            write(db, actor, op, {"visit": visit, "audio": 1, "last_seq": 0}, allowed={12})
    with pytest.raises(ValueError, match="project_not_allowed"):
        status(db, visit, {12})
    assert db.execute("SELECT count(*) FROM visit_audio").fetchone()[0] == 0
