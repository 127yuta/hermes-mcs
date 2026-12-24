"""訪問の録音を消す（#1421 の範囲1・6）: 取消し・断り・期限で消え、消した事実は残る。偽の時計と合成の PCM だけを使う。"""
import base64
import os
import time

import pytest

import homecare_api
import homecare_audio as audio
import homecare_audio_retention as retention
import homecare_catalog
import homecare_links as links
import homecare_records as records
import homecare_store
import homecare_visits as visits
import pharmacy_records_reports as records_reports
from homecare_store import Conflict, transaction

REGISTRY = homecare_catalog.registry(["pharmacy"])
DAY = 86400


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


def recorded(db, actor, visit, now=1000.0):
    """One sealed segment of one second of synthetic sound, recorded at ``now``."""
    context = {"staff_id": actor, "resident": True, "auth_method": "session"}
    with transaction(db):
        segment = audio.start_tx(db, visit, actor=actor, actor_context=context, now=now)
        audio.piece_tx(db, visit, segment["audio_id"], 0, base64.b64encode(b"\x07" * 32000).decode(), actor=actor,
                       actor_context=context, now=now + 1)
        audio.stop_tx(db, visit, segment["audio_id"], 0, actor=actor, now=now + 1)
    return segment["audio_id"]


def files(db):
    root = audio.root_for(db)
    return sorted(os.listdir(root)) if root.exists() else []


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
    assert answer["deleted_segments"] == 1 and answer["record"]["recording"] == "revoked"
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


def test_changing_only_the_cloud_item_keeps_the_sound(world):
    db, actor, patient, _ = world
    audio_id = recorded(db, actor, new_visit(db, actor, patient), now=time.time())
    assert agree(db, actor, patient, expected=1, cloud_text="agreed")["deleted_segments"] == 0
    assert row(db, audio_id)["state"] == "sealed" and len(files(db)) == 1


def test_a_refusal_deletes_only_that_visits_sound(world):
    db, actor, patient, _ = world
    now = time.time()
    first, second = new_visit(db, actor, patient), new_visit(db, actor, patient)
    kept = recorded(db, actor, first, now=now)
    gone = recorded(db, actor, second, now=now)
    answer = homecare_api.write(db, "audio.refuse", {"actor": actor, "visit": second}, registry=REGISTRY, allowed=None)
    assert answer == {"visit_id": second, "refused": True, "deleted_segments": 1}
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
    # 一度だけ記録する
    retention.purge(db, now=1000.0 + 31 * DAY)
    assert db.execute("SELECT count(*) FROM audit_events WHERE kind='audio.delete'").fetchone()[0] == 1


def test_a_reader_sees_the_period_end_before_the_periodic_deletion_runs(world):
    db, actor, patient, _ = world
    visit = new_visit(db, actor, patient)
    recorded(db, actor, visit, now=1000.0)
    assert audio.status(db, visit, now=1000.0 + 30 * DAY + 5)["segments"][0]["state"] == "deleted"


def test_confirming_the_visit_record_starts_the_period_again_once(world):
    db, actor, patient, _ = world
    visit = new_visit(db, actor, patient)
    audio_id = recorded(db, actor, visit, now=1000.0)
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
    assert len(files(db)) == 1
    monkeypatch.setattr(os, "unlink", real)
    assert retention.purge(db, now=1000.0 + 32 * DAY)["removed"] == 1
    assert files(db) == [] and row(db, audio_id)["purged_at"] is not None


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
    context = {"staff_id": actor, "resident": True, "auth_method": "session"}
    with transaction(db):
        segment = audio.start_tx(db, visit, actor=actor, actor_context=context, now=1000.0)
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


def test_a_ledger_before_the_audio_tables_is_left_alone(tmp_path):
    bare = homecare_store.connect(tmp_path / "old.db", (), migrate=False)
    try:
        assert retention.purge(bare) == {"expired": 0, "removed": 0, "failed": 0, "orphans": 0}
    finally:
        bare.close()


def test_a_piece_after_the_revocation_is_not_stored(world):
    db, actor, patient, _ = world
    visit = new_visit(db, actor, patient)
    context = {"staff_id": actor, "resident": True, "auth_method": "session"}
    segment = homecare_api.write(db, "audio.start", {"actor": actor, "visit": visit}, registry=REGISTRY, allowed=None,
                                 actor_context=context)["segment"]
    homecare_api.write(db, "audio-consent.revoke", {"actor": actor, "patient": patient, "expected_version": 1,
                                                    "revoked_on": visits.site_today()}, registry=REGISTRY, allowed=None)
    with pytest.raises(Conflict, match="audio_not_allowed"):
        homecare_api.write(db, "audio.piece", {"actor": actor, "visit": visit, "audio": segment["audio_id"], "seq": 0,
                                               "pcm": base64.b64encode(b"\x00" * 20).decode()},
                           registry=REGISTRY, allowed=None, actor_context=context)
    assert files(db) == []
