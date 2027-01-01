-- 患者に結ぶ会議（退院前カンファレンス・サービス担当者会議等）の録音を visit_audio へ統合し、
-- 会議単位の録音拒否（meeting_audio_refusals）を追記専用で記録する。
-- visit_audio は visit_transcripts 等の子表から参照されているため、core 0071 と同じく
-- PRAGMA defer_foreign_keys = ON のもとで空の表へ置き換えてから行を戻す。
PRAGMA defer_foreign_keys = ON;
CREATE TABLE visit_audio_old AS SELECT * FROM visit_audio;
CREATE TABLE visit_audio_new (
  audio_id INTEGER PRIMARY KEY,
  visit_id INTEGER REFERENCES visits(visit_id),
  meeting_id INTEGER REFERENCES patient_meetings(meeting_id),
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  consent_id INTEGER NOT NULL REFERENCES audio_consents(consent_id),
  actor INTEGER NOT NULL REFERENCES staff(staff_id),
  visit_date TEXT NOT NULL CHECK (date(visit_date) IS visit_date),
  session_tag TEXT NOT NULL CHECK (length(session_tag) = 32 AND session_tag NOT GLOB '*[^0-9a-f]*'),
  state TEXT NOT NULL CHECK (state IN ('recording', 'sealed', 'interrupted', 'deleted')),
  version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
  next_seq INTEGER NOT NULL DEFAULT 0 CHECK (next_seq >= 0),
  samples INTEGER NOT NULL DEFAULT 0 CHECK (samples >= 0),
  has_gap INTEGER NOT NULL DEFAULT 0 CHECK (has_gap IN (0, 1)),
  last_digest TEXT NOT NULL DEFAULT '' CHECK (last_digest = '' OR length(last_digest) = 64),
  storage_key TEXT NOT NULL UNIQUE CHECK (length(storage_key) = 32 AND storage_key NOT GLOB '*[^0-9a-f]*'),
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  delete_after REAL NOT NULL,
  record_confirmed_at REAL,
  deleted_at REAL,
  deleted_reason TEXT CHECK (deleted_reason IS NULL OR deleted_reason IN ('revoked', 'refused', 'expired')),
  purged_at REAL,
  CHECK ((visit_id IS NOT NULL) != (meeting_id IS NOT NULL)),
  CHECK ((state = 'deleted') = (deleted_at IS NOT NULL)),
  CHECK ((deleted_at IS NULL) = (deleted_reason IS NULL)),
  CHECK (purged_at IS NULL OR deleted_at IS NOT NULL)
);
DROP TABLE visit_audio;
ALTER TABLE visit_audio_new RENAME TO visit_audio;
INSERT INTO visit_audio(
  audio_id, visit_id, meeting_id, patient_id, consent_id, actor, visit_date, session_tag,
  state, version, next_seq, samples, has_gap, last_digest, storage_key,
  created_at, updated_at, delete_after, record_confirmed_at, deleted_at, deleted_reason, purged_at
)
SELECT
  audio_id, visit_id, NULL, patient_id, consent_id, actor, visit_date, session_tag,
  state, version, next_seq, samples, has_gap, last_digest, storage_key,
  created_at, updated_at, delete_after, record_confirmed_at, deleted_at, deleted_reason, purged_at
FROM visit_audio_old;
DROP TABLE visit_audio_old;
CREATE UNIQUE INDEX visit_audio_recording ON visit_audio(visit_id) WHERE state = 'recording' AND visit_id IS NOT NULL;
CREATE UNIQUE INDEX visit_audio_meeting_recording ON visit_audio(meeting_id) WHERE state = 'recording' AND meeting_id IS NOT NULL;
CREATE INDEX visit_audio_visit ON visit_audio(visit_id, audio_id);
CREATE INDEX visit_audio_meeting ON visit_audio(meeting_id, audio_id) WHERE meeting_id IS NOT NULL;
CREATE INDEX visit_audio_patient ON visit_audio(patient_id) WHERE state <> 'deleted';
CREATE INDEX visit_audio_due ON visit_audio(delete_after) WHERE state <> 'deleted';
CREATE INDEX visit_audio_unpurged ON visit_audio(audio_id) WHERE deleted_at IS NOT NULL AND purged_at IS NULL;

-- その会議では録音しないと決めた記録。録音が1つも無くても残し、その会議では録音を始めさせない。
CREATE TABLE meeting_audio_refusals (
  meeting_id INTEGER PRIMARY KEY REFERENCES patient_meetings(meeting_id),
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  actor INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL
);
CREATE TRIGGER meeting_audio_refusals_append_only_update BEFORE UPDATE ON meeting_audio_refusals
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER meeting_audio_refusals_append_only_delete BEFORE DELETE ON meeting_audio_refusals
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
