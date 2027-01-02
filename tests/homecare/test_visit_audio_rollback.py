"""更新を戻したときの録音の同意と訪問ごとの断り。合成した2つのメモリー台帳で確かめる。"""
import sqlite3
import unittest
from unittest.mock import patch

import homecare_audio as audio
import homecare_audio_consent as consent
import homecare_audio_diarization_store as diarization
import homecare_audio_retention as retention
import homecare_catalog
import homecare_records as records
import homecare_store
import homecare_visits as visits
from test_visit_audio_live_policy import set_switch

REGISTRY = homecare_catalog.registry(["pharmacy"])


class AudioConsentRollback(unittest.TestCase):
    def setUp(self):
        self.db, self.newer = self.ledger(), self.ledger()
        homecare_store._migrate(self.db, homecare_store._migration_plan(REGISTRY.modules))
        self.actor = records.create(self.db, "staff", {"name": "合成職員", "qualifications": ["pharmacy.pharmacist"]},
                                    actor=None, registry=REGISTRY)["staff_id"]
        self.patient = self.add_patient(self.db)

    def ledger(self):
        db = sqlite3.connect(":memory:", isolation_level=None)
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def add_patient(self, db):
        return records.create(db, "patient", {"name": "合成患者", "phone": "0"}, actor=self.actor,
                              registry=REGISTRY)["patient_id"]

    def add_visit(self, db, patient):
        return visits.create(db, REGISTRY, {"patient_id": patient, "staff_id": self.actor, "kind": "pharmacy.home_visit",
                                           "visit_date": visits.site_today(), "start_time": "09:00", "status": "planned"},
                             actor=self.actor)["visit_id"]

    def record(self, db, patient, decision, version=0, actor=None, explained=None):
        values = {"explained_on": visits.site_today(), "recipient": "family", "recording": decision}
        if explained is not None:
            values["live_preview_explained"] = explained
        with homecare_store.transaction(db):
            return consent.record_tx(db, patient, values, expected_version=version, actor=actor or self.actor)[0]

    def offer_live_features(self):
        for key in (consent.LIVE_PREVIEW_KEY, consent.LIVE_SPEAKER_KEY):
            set_switch(self.db, self.actor, key)

    def separate(self, db, version, explained=None):
        values = {"explained_on": visits.site_today(), "explanation_version": "v1", "recipient": "family",
                  "decision": "agreed"}
        if explained is not None:
            values["live_speaker_explained"] = explained
        with homecare_store.transaction(db):
            diarization.record_tx(db, self.patient, values, expected_version=version, actor=self.actor)

    def carry(self):
        self.newer.row_factory = None  # The updater reads the newer ledger through a plain SQLite connection.
        self.newer.execute("PRAGMA query_only=ON")
        with homecare_store.transaction(self.db):
            return consent.carry_withdrawals(self.db, self.newer)

    def test_rollback_keeps_a_first_decline_without_any_audio(self):
        self.db.backup(self.newer)
        declined = self.record(self.newer, self.patient, "declined")
        with patch.object(audio, "hold") as hold:  # No recording directory is needed for this ledger-only check.
            retention.after_rollback(self.db, self.newer)
            hold.assert_called_once()
        self.assertEqual(consent.history(self.db, self.patient), [declined])
        self.assertIsNone(consent.recording_consent(self.db, self.patient))

    def test_rollback_never_widens_the_explained_scope(self):
        self.offer_live_features()
        narrowed, kept, ended = self.patient, self.add_patient(self.db), self.add_patient(self.db)
        for patient in (narrowed, kept, ended):
            self.record(self.db, patient, "agreed", explained=True)
        self.db.backup(self.newer)
        self.record(self.newer, narrowed, "agreed", 1)
        self.record(self.newer, narrowed, "agreed", 2, explained=True)  # explaining it again is not imported
        self.record(self.newer, kept, "agreed", 1, explained=True)
        self.record(self.newer, ended, "agreed", 1)
        self.record(self.newer, ended, "declined", 2)
        before = consent.latest(self.db, narrowed)
        # Only the refusal is returned: who still agrees keeps their sound.
        self.assertEqual(self.carry(), ([(ended, self.actor)], []))
        self.assertEqual(self.carry(), ([], []))
        self.assertEqual([consent.explained_live_scope(self.db, patient) for patient in (narrowed, kept, ended)],
                         [set(), {"live_preview"}, set()])
        after = consent.latest(self.db, narrowed)
        self.assertEqual((after["version"], after["recording"], after["explained_on"], after["recipient"]),
                         (2, "agreed", before["explained_on"], before["recipient"]))
        self.assertEqual(len(consent.history(self.db, kept)), 1)
        self.assertEqual([row["recording"] for row in consent.history(self.db, ended)], ["declined", "agreed"])

    def test_rollback_never_widens_the_speaker_scope(self):
        self.offer_live_features()
        self.record(self.db, self.patient, "agreed", explained=True)
        self.separate(self.db, 0, explained=True)
        self.db.backup(self.newer)
        self.separate(self.newer, 1)
        self.assertEqual(consent.explained_live_scope(self.db, self.patient), {"live_preview", "live_speaker"})
        self.newer.row_factory = None
        for _again in range(2):
            with homecare_store.transaction(self.db):
                self.assertEqual(diarization.carry_withdrawals(self.db, self.newer), [])
        self.assertEqual(consent.explained_live_scope(self.db, self.patient), {"live_preview"})
        self.assertEqual([(row["version"], row["decision"]) for row in diarization.history(self.db, self.patient)],
                         [(2, "agreed"), (1, "agreed")])

    def test_first_decline_survives_a_later_agreement_and_repeated_rollback(self):
        self.db.backup(self.newer)
        declined = self.record(self.newer, self.patient, "declined")
        self.record(self.newer, self.patient, "agreed", 1)
        self.assertEqual(self.carry(), ([(self.patient, self.actor)], []))
        self.assertEqual(self.carry(), ([], []))
        self.assertEqual(consent.history(self.db, self.patient), [declined])
        self.assertIsNone(consent.recording_consent(self.db, self.patient))

    def test_a_consent_given_and_withdrawn_after_the_copy_only_carries_its_withdrawal(self):
        self.db.backup(self.newer)
        self.record(self.newer, self.patient, "agreed")
        with homecare_store.transaction(self.newer):
            consent.revoke_tx(self.newer, self.patient, revoked_on=visits.site_today(), expected_version=1,
                              actor=self.actor)
        self.assertEqual(self.carry(), ([(self.patient, self.actor)], []))
        self.assertEqual(self.carry(), ([], []))
        self.assertEqual([(r["version"], r["recording"]) for r in consent.history(self.db, self.patient)],
                         [(1, "revoked")])

    def test_existing_decline_is_kept_and_no_agreement_is_imported(self):
        refused, unrecorded = self.add_patient(self.db), self.add_patient(self.db)
        self.record(self.db, self.patient, "agreed")
        original = self.record(self.db, refused, "declined")
        self.db.backup(self.newer)
        self.record(self.newer, refused, "agreed", 1)
        self.record(self.newer, refused, "declined", 2)
        self.record(self.newer, unrecorded, "agreed")
        with homecare_store.transaction(self.newer):
            consent.revoke_tx(self.newer, self.patient, revoked_on=visits.site_today(), expected_version=1, actor=self.actor)
        self.record(self.newer, self.patient, "agreed", 2)
        self.assertEqual(self.carry(), ([(self.patient, self.actor)], []))
        self.assertEqual([(r["version"], r["recording"]) for r in consent.history(self.db, self.patient)],
                         [(2, "revoked"), (1, "agreed")])
        self.assertEqual(consent.history(self.db, refused), [original])
        self.assertIsNone(consent.latest(self.db, unrecorded))

    def test_only_existing_patients_and_their_existing_visits_get_refusals(self):
        visit = self.add_visit(self.db, self.patient)
        self.db.backup(self.newer)
        later = self.add_patient(self.newer)
        self.record(self.newer, later, "declined")
        for key in (visit, self.add_visit(self.newer, self.patient), self.add_visit(self.newer, later)):
            with homecare_store.transaction(self.newer):
                audio.refuse_tx(self.newer, key, actor=self.actor)
        self.assertEqual(self.carry(), ([], [(visit, self.actor)]))
        self.assertEqual(self.carry(), ([], []))
        self.assertIsNone(consent.latest(self.db, later))
        self.assertTrue(audio.refused(self.db, visit))

    def test_missing_actor_aborts_the_entire_carry(self):
        other = self.add_patient(self.db)
        self.db.backup(self.newer)
        actor = records.create(self.newer, "staff", {"name": "合成職員B"}, actor=self.actor, registry=REGISTRY)["staff_id"]
        self.record(self.newer, self.patient, "declined")
        self.record(self.newer, other, "declined", actor=actor)
        with self.assertRaisesRegex(RuntimeError, "homecare_consent_actor_missing"):
            self.carry()
        self.assertIsNone(consent.latest(self.db, self.patient))

    def test_rollback_cannot_lose_a_refusal_for_an_existing_meeting(self):
        meeting = self.db.execute(
            "INSERT INTO patient_meetings(patient_id,kind,meeting_date,created_at,updated_at) VALUES(?,?,?,1,1)",
            (self.patient, "core.discharge_conference", visits.site_today()),
        ).lastrowid
        self.db.backup(self.newer)
        self.newer.execute("INSERT INTO meeting_audio_refusals VALUES(?,?,?,2)", (meeting, self.patient, self.actor))
        self.newer.row_factory = None
        legacy = self.ledger()
        self.db.backup(legacy)
        legacy.execute("DROP TABLE meeting_audio_refusals")
        with self.assertRaisesRegex(RuntimeError, "homecare_meeting_audio_refusal_unsupported"):
            retention.after_rollback(legacy, self.newer, staged=True)
        self.assertFalse(legacy.in_transaction)
        self.assertTrue(retention.after_rollback(self.db, self.newer, staged=True))
        self.assertTrue(audio.meeting_refused(self.db, meeting))
        self.assertTrue(retention.after_rollback(self.db, self.newer, staged=True))
        self.assertEqual(self.db.execute("SELECT count(*) FROM meeting_audio_refusals").fetchone()[0], 1)
