"""訪問の録音を消す（#1421 の範囲1・6）: 取消し・断り・期限で消え、消した事実は残る。偽の時計と合成の PCM だけを使う。"""
import base64
import os
import sqlite3
import time

import pytest

import homecare_api
import homecare_audio as audio
import homecare_audio_retention as retention
import homecare_catalog
import homecare_links as links
import homecare_records as records
import homecare_store
import homecare_transcription
import homecare_visits as visits
import pharmacy_records_reports as records_reports
from homecare_store import Conflict, transaction

REGISTRY = homecare_catalog.registry(["pharmacy"])
DAY = 86400
CONTEXT = {"resident": True, "auth_method": "session", "session_tag": "a" * 32}


@pytest.fixture(autouse=True)
def transcription_ready(monkeypatch):
    monkeypatch.setattr(homecare_transcription, "ready", lambda db, **kwargs: True)


@pytest.fixture
def world(tmp_path):
    db = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    actor = records.create(db, "staff", {"name": "合成 職員", "qualifications": ["pharmacy.pharmacist"]},
                           actor=None, registry=REGISTRY)["staff_id"]
    patient = records.create(db, "patient", {"name": "合成 花子", "phone": "0"}, actor=actor,
                             registry=REGISTRY)["patient_id"]
    links.link(db, patient, 11, actor=actor)
    db.execute("INSERT INTO homecare_settings(key,module,value_json,updated_by,updated_at,created_at)"
               " VALUES('core.audio.recording_enabled','core','true',?,1,1)", (actor,))
    agree(db, actor, patient)
    yield db, actor, patient, tmp_path
    db.close()


def agree(db, actor, patient, expected=0, **values):
    return homecare_api.write(db, "audio-consent.record", {
        "actor": actor, "patient": patient, "expected_version": expected,
        "values": {"explained_on": visits.site_today(), "recipient": "self", "recording": "agreed", **values}},
        registry=REGISTRY, allowed=None)


def new_visit(db, actor, patient):
    return visits.create(db, REGISTRY, {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit",
                                        "visit_date": visits.site_today(), "start_time": "09:00", "status": "planned"},
                         actor=actor)["visit_id"]


def begin(db, actor, visit, now):
    shown = audio.status(db, visit, actor_context={**CONTEXT, "staff_id": actor}, now=now)
    return audio.start_tx(db, visit, actor=actor, actor_context={**CONTEXT, "staff_id": actor},
                          expected_version=shown["visit_version"], consent_id=shown["consent_id"], now=now)


def recorded(db, actor, visit, now=1000.0):
    """One sealed segment of one second of synthetic sound, recorded at ``now``."""
    with transaction(db):
        segment = begin(db, actor, visit, now)
        audio.piece_tx(db, visit, segment["audio_id"], 0, base64.b64encode(b"\x07" * 32000).decode(), actor=actor,
                       actor_context={**CONTEXT, "staff_id": actor}, now=now + 1)
        audio.stop_tx(db, visit, segment["audio_id"], 0, actor=actor, reason="stopped", now=now + 1)
    return segment["audio_id"]


def files(db):
    """録音フォルダの中身。台帳の行数を控えた印（.ledger-mark）は音声ではないので数えない。"""
    root = audio.root_for(db)
    return [name for name in sorted(os.listdir(root)) if name != ".ledger-mark"] if root.exists() else []


def row(db, audio_id):
    return db.execute("SELECT state,deleted_reason,deleted_at,purged_at,delete_after,record_confirmed_at "
                      "FROM visit_audio WHERE audio_id=?", (audio_id,)).fetchone()


def test_revoking_the_consent_deletes_the_sound_at_once_and_keeps_the_fact(world):
    db, actor, patient, _ = world
    visit = new_visit(db, actor, patient)
    audio_id = recorded(db, actor, visit, now=time.time())
    assert len(files(db)) == 1
    answer = homecare_api.write(db, "audio-consent.revoke", {"actor": actor, "patient": patient, "expected_version": 1,
                                                             "revoked_on": visits.site_today()},
                                registry=REGISTRY, allowed=None)
    assert (answer["deleted_segments"], answer["pending_segments"], answer["record"]["recording"]) == (1, 0, "revoked")
    found = row(db, audio_id)
    assert (found["state"], found["deleted_reason"]) == ("deleted", "revoked") and found["purged_at"] is not None
    assert files(db) == []
    deletion = db.execute("SELECT actor_staff_id,after_json FROM audit_events WHERE kind='audio.delete'").fetchone()
    assert deletion["actor_staff_id"] == actor and '"reason": "revoked"' in deletion["after_json"]
    # 同意の行は消さない。音声の行も消した事実として残る。
    assert db.execute("SELECT count(*) FROM audio_consents").fetchone()[0] == 2
    assert audio.status(db, visit)["segments"][0]["state"] == "deleted"
    assert audio.status(db, visit)["blocked"] == "no_consent"


def test_a_new_decline_takes_the_consent_away_like_a_revocation(world):
    db, actor, patient, _ = world
    audio_id = recorded(db, actor, new_visit(db, actor, patient), now=time.time())
    assert agree(db, actor, patient, expected=1, recording="declined")["deleted_segments"] == 1
    assert row(db, audio_id)["deleted_reason"] == "revoked" and files(db) == []


def test_recording_the_same_consent_again_keeps_the_sound(world):
    db, actor, patient, _ = world
    audio_id = recorded(db, actor, new_visit(db, actor, patient), now=time.time())
    assert agree(db, actor, patient, expected=1)["deleted_segments"] == 0
    assert row(db, audio_id)["state"] == "sealed" and len(files(db)) == 1


def test_a_refusal_deletes_only_that_visits_sound(world):
    db, actor, patient, _ = world
    now = time.time()
    first, second = new_visit(db, actor, patient), new_visit(db, actor, patient)
    kept = recorded(db, actor, first, now=now)
    gone = recorded(db, actor, second, now=now)
    answer = homecare_api.write(db, "audio.refuse", {"actor": actor, "visit": second}, registry=REGISTRY, allowed=None)
    assert answer == {"visit_id": second, "refused": True, "deleted_segments": 1, "pending_segments": 0}
    assert row(db, gone)["deleted_reason"] == "refused" and row(db, kept)["state"] == "sealed"
    assert len(files(db)) == 1


def test_unconfirmed_sound_expires_thirty_days_after_recording(world):
    db, actor, patient, _ = world
    audio_id = recorded(db, actor, new_visit(db, actor, patient), now=1000.0)
    assert row(db, audio_id)["delete_after"] == 1000.0 + 30 * DAY
    assert retention.purge(db, now=1000.0 + 30 * DAY - 1)["expired"] == 0
    assert row(db, audio_id)["state"] == "sealed" and len(files(db)) == 1
    assert retention.purge(db, now=1000.0 + 30 * DAY)["expired"] == 1
    found = row(db, audio_id)
    assert (found["state"], found["deleted_reason"]) == ("deleted", "expired") and files(db) == []
    deletion = db.execute("SELECT actor_staff_id,system_code FROM audit_events WHERE kind='audio.delete'").fetchone()
    assert (deletion["actor_staff_id"], deletion["system_code"]) == (None, "core.audio_retention")
    # 印を付けた監査と、ファイルを消し終えた監査を分けて、それぞれ一度だけ記録する
    retention.purge(db, now=1000.0 + 31 * DAY)
    for kind in ("audio.delete", "audio.purged"):
        assert db.execute("SELECT count(*) FROM audit_events WHERE kind=?", (kind,)).fetchone()[0] == 1


def test_a_reader_sees_the_period_end_before_the_periodic_deletion_runs(world):
    db, actor, patient, _ = world
    visit = new_visit(db, actor, patient)
    recorded(db, actor, visit, now=1000.0)
    assert audio.status(db, visit, now=1000.0 + 30 * DAY + 5)["segments"][0]["state"] == "deleted"


def test_confirming_the_visit_record_starts_the_period_again_once(world):
    db, actor, patient, _ = world
    visit = new_visit(db, actor, patient)
    # Confirming reads the real clock, so the sound is recorded on it too (still inside its period when confirmed).
    audio_id = recorded(db, actor, visit, now=time.time())
    with transaction(db):
        record = records_reports.create_tx(db, {"visit_id": visit, "patient_id": patient,
                                                "patient_specific": "合成の所見"}, actor=actor)
    with transaction(db):
        records_reports.confirm_tx(db, REGISTRY, record["record_id"], expected_version=record["version"], actor=actor)
    confirmed = row(db, audio_id)
    assert confirmed["record_confirmed_at"] is not None
    assert confirmed["delete_after"] == pytest.approx(confirmed["record_confirmed_at"] + 30 * DAY)
    # 訂正などでもう一度呼ばれても延ばさない
    with transaction(db):
        assert retention.mark_confirmed_tx(db, visit, confirmed["record_confirmed_at"] + 10 * DAY) == 0


def test_confirming_a_record_does_not_extend_a_silent_microphones_deadline(world):
    db, actor, patient, _ = world
    visit = new_visit(db, actor, patient)
    with transaction(db):
        segment = begin(db, actor, visit, 1000.0)
        assert retention.mark_confirmed_tx(db, visit, 1000.0 + audio.IDLE_SECONDS) == 1
    retention.purge(db, now=1001.0 + audio.IDLE_SECONDS)
    saved = whole(db, segment["audio_id"])
    assert saved["state"] == "interrupted" and saved["has_gap"]
    assert saved["delete_after"] == 1000.0 + audio.IDLE_SECONDS + 30 * DAY


def test_a_confirmation_never_revives_sound_past_its_period(world):
    db, actor, patient, _ = world
    visit = new_visit(db, actor, patient)
    audio_id = recorded(db, actor, visit, now=1000.0)
    with transaction(db):
        assert retention.mark_confirmed_tx(db, visit, 1000.0 + 31 * DAY) == 0
    assert row(db, audio_id)["delete_after"] == 1000.0 + 30 * DAY


def test_a_file_that_cannot_be_removed_is_retried_on_the_next_pass(world, monkeypatch):
    db, actor, patient, _ = world
    audio_id = recorded(db, actor, new_visit(db, actor, patient), now=1000.0)
    real = os.unlink

    def refuse(*args, **kwargs):
        raise PermissionError("synthetic")
    monkeypatch.setattr(os, "unlink", refuse)
    counts = retention.purge(db, now=1000.0 + 31 * DAY)
    assert (counts["expired"], counts["failed"]) == (1, 1)
    assert row(db, audio_id)["state"] == "deleted" and row(db, audio_id)["purged_at"] is None
    assert audio.status(db, new_visit_of(db, audio_id))["segments"][0]["purged_at"] is None  # shown as waiting
    assert len(files(db)) == 1
    monkeypatch.setattr(os, "unlink", real)
    assert retention.purge(db, now=1000.0 + 32 * DAY)["removed"] == 1
    assert files(db) == [] and row(db, audio_id)["purged_at"] is not None


def new_visit_of(db, audio_id):
    return db.execute("SELECT visit_id FROM visit_audio WHERE audio_id=?", (audio_id,)).fetchone()[0]


def test_a_name_that_is_not_a_sound_file_is_never_counted_as_removed(world, monkeypatch):
    db, actor, patient, _ = world
    audio_id = recorded(db, actor, new_visit(db, actor, patient), now=1000.0)
    monkeypatch.setattr(retention, "_unlink", lambda dir_fd, key: False)
    counts = retention.purge(db, now=1000.0 + 31 * DAY)
    assert (counts["removed"], counts["failed"]) == (0, 1)
    assert row(db, audio_id)["purged_at"] is None
    assert db.execute("SELECT count(*) FROM audit_events WHERE kind='audio.purged'").fetchone()[0] == 0


def test_a_revocation_whose_file_cannot_be_removed_says_it_is_still_waiting(world, monkeypatch):
    db, actor, patient, _ = world
    recorded(db, actor, new_visit(db, actor, patient), now=time.time())

    def refuse(*args, **kwargs):
        raise PermissionError("synthetic")
    monkeypatch.setattr(os, "unlink", refuse)
    answer = homecare_api.write(db, "audio-consent.revoke", {"actor": actor, "patient": patient, "expected_version": 1,
                                                             "revoked_on": visits.site_today()},
                                registry=REGISTRY, allowed=None)
    assert (answer["deleted_segments"], answer["pending_segments"]) == (1, 1)


def test_a_file_the_intake_would_refuse_is_never_cut(world):
    db, actor, patient, _ = world
    audio_id = recorded(db, actor, new_visit(db, actor, patient), now=time.time())
    [name] = files(db)
    path = audio.root_for(db) / name
    os.unlink(path)
    path.write_bytes(b"\x09" * 64000)
    os.chmod(path, 0o644)
    retention.purge(db)
    assert path.stat().st_size == 64000 and row(db, audio_id)["state"] == "sealed"


def test_a_tail_no_piece_was_counted_for_is_cut_to_the_confirmed_length(world):
    db, actor, patient, _ = world
    audio_id = recorded(db, actor, new_visit(db, actor, patient), now=time.time())
    [name] = files(db)
    with open(audio.root_for(db) / name, "ab") as handle:
        handle.write(b"\x09" * 10)
    retention.purge(db)
    assert (audio.root_for(db) / name).stat().st_size == 32000
    assert row(db, audio_id)["state"] == "sealed"


def whole(db, audio_id):
    return db.execute("SELECT * FROM visit_audio WHERE audio_id=?", (audio_id,)).fetchone()


def turn_on(db, actor):
    """A person turns recording on in the settings, after the hold (later than the mark was written)."""
    db.execute("UPDATE homecare_settings SET value_json='true',updated_by=?,updated_at=? "
               "WHERE key='core.audio.recording_enabled'", (actor, time.time() + 5))


def setting(db):
    return db.execute("SELECT value_json FROM homecare_settings WHERE key='core.audio.recording_enabled'").fetchone()[0]


@pytest.mark.parametrize("ahead", [1, 2])
def test_a_ledger_put_back_by_hand_holds_recording_and_listening_until_a_person_turns_it_on(world, ahead):
    db, actor, patient, _ = world
    visit = new_visit(db, actor, patient)
    audio_id = recorded(db, actor, visit, now=time.time())
    assert audio.recording_enabled(db) and not audio.restored(db)
    assert audio.playable(db, whole(db, audio_id))
    # The folder saw a newer ledger (more consent rows) than this one: an older copy was put in its place.
    (audio.root_for(db) / ".ledger-mark").write_text(str(audio.ledger_mark(db) + ahead))
    assert audio.restored(db) and not audio.recording_enabled(db)
    assert audio.status(db, visit)["blocked"] == "disabled"
    assert not audio.playable(db, whole(db, audio_id))  # the older ledger's consent is not trusted for listening
    # A consent recorded before the periodic purge ran is written, but cannot make the counts look even again.
    another = records.create(db, "patient", {"name": "合成 次郎", "phone": "0"}, actor=actor,
                             registry=REGISTRY)["patient_id"]
    agree(db, actor, another)
    assert db.execute("SELECT count(*) FROM audio_consents WHERE patient_id=?", (another,)).fetchone()[0] == 1
    assert audio.restored(db) and setting(db) == "false"
    change = db.execute("SELECT actor_staff_id,system_code FROM audit_events WHERE kind='settings.update'").fetchone()
    assert (change["actor_staff_id"], change["system_code"]) == (None, "core.audio_retention")
    # The hold outlives the purge and more consents; only a person turning recording on lifts it.
    retention.purge(db)
    agree(db, actor, another, expected=1)
    assert audio.restored(db) and not audio.recording_enabled(db)
    db.execute("UPDATE homecare_settings SET value_json='true' WHERE key='core.audio.recording_enabled'")
    assert audio.restored(db), "the system's own value is not a person's decision"
    turn_on(db, actor)
    # A read never lifts it; the periodic purge writes the count back under the write lock.
    assert audio.restored(db)
    retention.purge(db)
    assert (audio.root_for(db) / ".ledger-mark").read_text() == str(audio.ledger_mark(db))
    assert not audio.restored(db) and audio.recording_enabled(db) and audio.playable(db, whole(db, audio_id))


def turn_off(db, actor):
    db.execute("UPDATE homecare_settings SET value_json='false',updated_by=?,updated_at=? "
               "WHERE key='core.audio.recording_enabled'", (actor, time.time() + 10))


def admin_sets(db, actor, value, *, allowed=None):
    """An administrator saves the recording setting through the settings screen's write."""
    db.execute("UPDATE staff SET admin=1 WHERE staff_id=?", (actor,))
    version = db.execute("SELECT version FROM homecare_settings WHERE key='core.audio.recording_enabled'").fetchone()[0]
    homecare_api.write(db, "settings.update", {"actor": actor, "reason": "合成の確認", "changes": [
        {"key": "core.audio.recording_enabled", "value": value, "expected_version": version}]},
        registry=REGISTRY, allowed=allowed, actor_context={**CONTEXT, "staff_id": actor})


def held(db, actor):
    """A ledger put back by hand, seen and held by the periodic purge."""
    mark = audio.root_for(db) / ".ledger-mark"
    mark.write_text(str(audio.ledger_mark(db) + 1))
    retention.purge(db)
    assert mark.read_text() == "restored" and audio.restored(db) and setting(db) == "false"
    return mark


def test_a_failed_scoped_settings_commit_cannot_lift_the_hold(world):
    db, actor, patient, _ = world
    audio_id = recorded(db, actor, new_visit(db, actor, patient), now=time.time())
    mark = held(db, actor)

    def deny_commit(action, arg, *_):
        if action == sqlite3.SQLITE_TRANSACTION and arg == "COMMIT":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    db.set_authorizer(deny_commit)
    try:
        with pytest.raises(sqlite3.DatabaseError):
            admin_sets(db, actor, True, allowed={11})
    finally:
        db.set_authorizer(None)
    assert mark.read_text() == "restored" and setting(db) == "false"
    assert not audio.playable(db, whole(db, audio_id))
    admin_sets(db, actor, True, allowed={11})
    assert audio.playable(db, whole(db, audio_id))


def test_turning_recording_on_again_lifts_the_hold_so_turning_it_off_keeps_listening(world):
    db, actor, patient, _ = world
    audio_id = recorded(db, actor, new_visit(db, actor, patient), now=time.time())
    mark = held(db, actor)
    # On, then off again, with no read and no purge in between: the save itself wrote the count back.
    admin_sets(db, actor, True)
    assert mark.read_text() == str(audio.ledger_mark(db))
    admin_sets(db, actor, False)
    assert not audio.restored(db) and not audio.recording_enabled(db)
    assert audio.playable(db, whole(db, audio_id)), "recording off does not stop listening"


def test_a_count_that_cannot_be_written_back_keeps_everything_stopped_until_the_purge(world, monkeypatch):
    db, actor, patient, _ = world
    audio_id = recorded(db, actor, new_visit(db, actor, patient), now=time.time())
    mark = held(db, actor)
    real = os.replace

    def refuse(*args, **kwargs):
        raise OSError("合成の失敗")
    monkeypatch.setattr(os, "replace", refuse)
    admin_sets(db, actor, True)
    # Not written: recording, listening and summaries (which ask restored) stay stopped.
    assert mark.read_text() == "restored"
    assert audio.restored(db) and not audio.recording_enabled(db) and not audio.playable(db, whole(db, audio_id))
    assert not any(name.startswith(".ledger-mark.") for name in os.listdir(audio.root_for(db))), "no temporary left"
    # Another failed try and a new consent must not undo the administrator's decision.
    retention.purge(db)
    another = records.create(db, "patient", {"name": "合成 次郎", "phone": "0"}, actor=actor,
                             registry=REGISTRY)["patient_id"]
    agree(db, actor, another)
    assert setting(db) == "true" and audio.restored(db)
    monkeypatch.setattr(os, "replace", real)
    retention.purge(db)
    assert mark.read_text() == str(audio.ledger_mark(db))
    assert not audio.restored(db) and audio.recording_enabled(db) and audio.playable(db, whole(db, audio_id))


@pytest.mark.parametrize("failure", [sqlite3.OperationalError("database is locked"), OSError("合成の失敗")])
def test_a_saved_setting_is_answered_as_saved_when_the_hold_cannot_be_lifted_yet(world, monkeypatch, failure):
    db, actor, patient, _ = world
    audio_id = recorded(db, actor, new_visit(db, actor, patient), now=time.time())
    mark = held(db, actor)

    def busy(db):
        raise failure
    with monkeypatch.context() as patched:
        patched.setattr(audio, "release", busy)
        admin_sets(db, actor, True)  # no error: the setting was saved
    assert setting(db) == "true" and mark.read_text() == "restored"
    assert audio.restored(db) and not audio.playable(db, whole(db, audio_id))
    retention.purge(db)
    assert mark.read_text() == str(audio.ledger_mark(db)) and audio.playable(db, whole(db, audio_id))


def test_a_ledger_whose_mark_alone_was_lost_stops_listening_before_any_purge(world):
    """The folder and its sound are there, the mark is gone: nothing waits for the purge to notice."""
    db, actor, patient, _ = world
    audio_id = recorded(db, actor, new_visit(db, actor, patient), now=time.time())
    assert audio.playable(db, whole(db, audio_id))
    os.unlink(audio.root_for(db) / ".ledger-mark")
    assert files(db), "the sound is still there"
    # restored is what the summary of the conversation asks too (pharmacy_conversation.collect).
    assert audio.restored(db) and not audio.recording_enabled(db) and not audio.playable(db, whole(db, audio_id))
    # A later consent does not give the folder a fresh count: it is held instead.
    another = records.create(db, "patient", {"name": "合成 次郎", "phone": "0"}, actor=actor,
                             registry=REGISTRY)["patient_id"]
    agree(db, actor, another)
    assert (audio.root_for(db) / ".ledger-mark").read_text() == "restored"


def test_a_ledger_with_consents_but_no_mark_is_held(world):
    """The ledger was put on another Mac (or the folder went away): its consents are not trusted as they are."""
    db, actor, patient, _ = world
    visit = new_visit(db, actor, patient)
    os.unlink(audio.root_for(db) / ".ledger-mark")
    assert retention.purge(db)["restored"] is True
    assert audio.restored(db) and setting(db) == "false"
    with pytest.raises(ValueError, match="module_disabled"):
        with transaction(db):
            begin(db, actor, visit, time.time())


def test_a_start_on_a_ledger_put_back_is_refused_and_the_hold_is_kept(world):
    db, actor, patient, _ = world
    visit = new_visit(db, actor, patient)
    (audio.root_for(db) / ".ledger-mark").write_text(str(audio.ledger_mark(db) + 1))
    with pytest.raises(ValueError, match="module_disabled"):
        with transaction(db):
            audio.start_tx(db, visit, actor=actor, actor_context={**CONTEXT, "staff_id": actor},
                           expected_version=1, consent_id=1)
    # The refused start rolled back, but the folder keeps the hold: adding a row cannot even the counts.
    agree(db, actor, records.create(db, "patient", {"name": "合成 次郎", "phone": "0"}, actor=actor,
                                    registry=REGISTRY)["patient_id"])
    assert audio.restored(db)


def test_a_failed_hold_does_not_let_a_new_consent_hide_a_put_back(world, monkeypatch):
    db, actor, patient, _ = world
    audio_id = recorded(db, actor, new_visit(db, actor, patient), now=time.time())
    another = records.create(db, "patient", {"name": "合成 次郎", "phone": "0"}, actor=actor,
                             registry=REGISTRY)["patient_id"]
    mark = audio.root_for(db) / ".ledger-mark"
    mark.write_text(str(audio.ledger_mark(db) + 1))

    def refuse(*args, **kwargs):
        raise OSError("合成の失敗")

    monkeypatch.setattr(os, "replace", refuse)
    with pytest.raises(OSError, match="storage_unavailable"):
        agree(db, actor, another)
    assert audio.ledger_mark(db) == 1 and audio.restored(db)
    assert not audio.playable(db, whole(db, audio_id))


def test_a_link_in_place_of_the_audio_folder_stops_a_consent_without_a_hold(world):
    db, actor, patient, tmp_path = world
    visit = new_visit(db, actor, patient)
    root = audio.root_for(db)
    moved = tmp_path / "moved"
    root.rename(moved)
    root.symlink_to(moved, target_is_directory=True)
    assert audio.restored(db) and audio.status(db, visit)["blocked"] == "disabled"
    another = records.create(db, "patient", {"name": "合成 次郎", "phone": "0"}, actor=actor,
                             registry=REGISTRY)["patient_id"]
    with pytest.raises(OSError, match="storage_unavailable"):
        agree(db, actor, another)
    assert db.execute("SELECT count(*) FROM audio_consents WHERE patient_id=?", (another,)).fetchone()[0] == 0


def test_an_update_rollback_keeps_what_was_taken_back_since_and_turns_recording_off(world, tmp_path):
    db, actor, patient, _ = world
    kept_visit, refused_visit = new_visit(db, actor, patient), new_visit(db, actor, patient)
    kept = recorded(db, actor, kept_visit, now=time.time())
    refused = recorded(db, actor, refused_visit, now=time.time())
    newer_path = tmp_path / "newer.db"
    db.execute("VACUUM INTO ?", (str(newer_path),))
    newer = homecare_store.connect(newer_path, REGISTRY.modules)
    try:
        homecare_api.write(newer, "audio.refuse", {"actor": actor, "visit": refused_visit}, registry=REGISTRY,
                           allowed=None)
        homecare_api.write(newer, "audio-consent.revoke", {"actor": actor, "patient": patient, "expected_version": 1,
                                                           "revoked_on": visits.site_today()},
                           registry=REGISTRY, allowed=None)
    finally:
        newer.close()
    plain = sqlite3.connect(newer_path)  # read by position, as the rollback reads the ledger it replaced
    try:
        retention.after_rollback(db, plain)
    finally:
        plain.close()
    current = db.execute("SELECT version,recording FROM audio_consents WHERE patient_id=? ORDER BY version DESC",
                         (patient,)).fetchone()
    assert tuple(current) == (2, "revoked")
    assert db.execute("SELECT count(*) FROM visit_audio_refusals WHERE visit_id=?", (refused_visit,)).fetchone()[0] == 1
    assert {row(db, kept)["deleted_reason"], row(db, refused)["deleted_reason"]} <= {"revoked", "refused"}
    assert row(db, kept)["state"] == row(db, refused)["state"] == "deleted"
    assert setting(db) == "false"
    # The ledger put back stays held after the next consent, until a person turns recording on.
    agree(db, actor, records.create(db, "patient", {"name": "合成 次郎", "phone": "0"}, actor=actor,
                                    registry=REGISTRY)["patient_id"])
    assert audio.restored(db)


def test_deletion_runs_with_recording_switched_off(world):
    db, actor, patient, _ = world
    audio_id = recorded(db, actor, new_visit(db, actor, patient), now=1000.0)
    db.execute("UPDATE homecare_settings SET value_json='false' WHERE key='core.audio.recording_enabled'")
    assert retention.purge(db, now=1000.0 + 31 * DAY)["expired"] == 1
    assert row(db, audio_id)["state"] == "deleted"
    # 設定を切っていても、取消しで消える
    other = recorded_after_reenable(db, actor, patient)
    db.execute("UPDATE homecare_settings SET value_json='false' WHERE key='core.audio.recording_enabled'")
    homecare_api.write(db, "audio-consent.revoke", {"actor": actor, "patient": patient, "expected_version": 1,
                                                    "revoked_on": visits.site_today()}, registry=REGISTRY, allowed=None)
    assert row(db, other)["deleted_reason"] == "revoked"


def recorded_after_reenable(db, actor, patient):
    db.execute("UPDATE homecare_settings SET value_json='true' WHERE key='core.audio.recording_enabled'")
    return recorded(db, actor, new_visit(db, actor, patient), now=time.time())


def test_a_left_recording_is_closed_with_a_gap(world):
    db, actor, patient, _ = world
    visit = new_visit(db, actor, patient)
    with transaction(db):
        segment = begin(db, actor, visit, 1000.0)
    retention.purge(db, now=1000.0 + audio.IDLE_SECONDS + 1)
    assert tuple(db.execute("SELECT state,has_gap FROM visit_audio WHERE audio_id=?",
                            (segment["audio_id"],)).fetchone()) == ("interrupted", 1)


def test_files_no_row_names_are_swept_and_others_left_alone(world):
    db, actor, patient, _ = world
    recorded(db, actor, new_visit(db, actor, patient), now=time.time())
    root = audio.root_for(db)
    (root / ("ab" * 16)).write_bytes(b"\x00")
    (root / "合成のメモ.txt").write_bytes(b"\x00")
    assert retention.purge(db)["orphans"] == 1
    assert len([name for name in files(db) if len(name) == 32]) == 1 and "合成のメモ.txt" in files(db)


def test_a_bare_connection_without_the_registry_can_purge(world):
    """The run_check housekeeping opens the ledger without migrations or modules."""
    db, actor, patient, tmp_path = world
    audio_id = recorded(db, actor, new_visit(db, actor, patient), now=1000.0)
    bare = homecare_store.connect(tmp_path / "homecare.db", (), migrate=False)
    try:
        assert retention.purge(bare, now=1000.0 + 31 * DAY)["removed"] == 1
    finally:
        bare.close()
    assert row(db, audio_id)["state"] == "deleted" and files(db) == []


def test_an_office_without_a_consent_never_gets_an_audio_folder(tmp_path, monkeypatch):
    """The periodic purge runs everywhere; only a recorded consent or refusal gives it something to remember."""
    db = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    try:
        retention.purge(db)
        assert not audio.root_for(db).exists() and not audio.restored(db)
        actor = records.create(db, "staff", {"name": "合成 職員", "qualifications": ["pharmacy.pharmacist"]},
                               actor=None, registry=REGISTRY)["staff_id"]
        patient = records.create(db, "patient", {"name": "合成 花子", "phone": "0"}, actor=actor,
                                 registry=REGISTRY)["patient_id"]
        # Let the periodic job take the write lock immediately after the first commit.
        save = audio.save_mark
        purges = []

        def purge_first(db):
            assert not db.in_transaction
            monkeypatch.setattr(audio, "save_mark", save)
            purges.append(retention.purge(db)["restored"])
            save(db)

        monkeypatch.setattr(audio, "save_mark", purge_first)
        agree(db, actor, patient)
        assert purges == [False] and not audio.restored(db)
        assert (audio.root_for(db) / ".ledger-mark").read_text() == "1" and files(db) == []
    finally:
        db.close()


def test_a_ledger_before_the_audio_tables_is_left_alone(tmp_path):
    bare = homecare_store.connect(tmp_path / "old.db", (), migrate=False)
    try:
        assert retention.purge(bare) == {"expired": 0, "removed": 0, "failed": 0, "orphans": 0, "restored": False}
    finally:
        bare.close()


def test_a_piece_after_the_revocation_is_not_stored(world):
    db, actor, patient, _ = world
    visit = new_visit(db, actor, patient)
    context = {**CONTEXT, "staff_id": actor}
    shown = audio.status(db, visit, actor_context=context)
    segment = homecare_api.write(db, "audio.start", {"actor": actor, "visit": visit,
                                                     "expected_visit_version": shown["visit_version"],
                                                     "consent_id": shown["consent_id"]},
                                 registry=REGISTRY, allowed=None, actor_context=context)["segment"]
    homecare_api.write(db, "audio-consent.revoke", {"actor": actor, "patient": patient, "expected_version": 1,
                                                    "revoked_on": visits.site_today()}, registry=REGISTRY, allowed=None)
    with pytest.raises(Conflict, match="audio_not_allowed"):
        homecare_api.write(db, "audio.piece", {"actor": actor, "visit": visit, "audio": segment["audio_id"], "seq": 0,
                                               "pcm": base64.b64encode(b"\x00" * 20).decode()},
                           registry=REGISTRY, allowed=None, actor_context=context)
    assert files(db) == []
