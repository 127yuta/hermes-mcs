-- 訪問録音文字の話者役割・発言話者例外・原文保持の訂正追記履歴（#1693・#1695）。
-- 3テーブルすべて追記専用（APPEND_ONLY）とし、更新・削除をトリガーで禁止する。
-- 原文（visit_transcript_segments）は一切変更せず、匿名話者対応と任意表示名は原音の保持期限内で扱う。

CREATE TABLE visit_transcript_speaker_roles (
  role_event_id INTEGER PRIMARY KEY,
  audio_id INTEGER NOT NULL REFERENCES visit_audio(audio_id),
  visit_id INTEGER NOT NULL REFERENCES visits(visit_id),
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  transcript_version INTEGER NOT NULL CHECK (transcript_version > 0),
  diarization_version INTEGER NOT NULL DEFAULT 0 CHECK (diarization_version >= 0),
  speaker_label TEXT NOT NULL CHECK (length(speaker_label) BETWEEN 1 AND 32),
  role TEXT NOT NULL CHECK (role IN (
    'patient', 'family', 'pharmacist', 'physician', 'nurse', 'caregiver', 'other', 'unknown', 'cleared'
  )),
  display_name TEXT NOT NULL DEFAULT '' CHECK (length(display_name) <= 40),
  operation_id TEXT NOT NULL UNIQUE CHECK (length(operation_id) BETWEEN 8 AND 80),
  version INTEGER NOT NULL CHECK (version > 0),
  actor INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL,
  UNIQUE (audio_id, transcript_version, speaker_label, version),
  CHECK (role <> 'cleared' OR display_name = '')
);
CREATE INDEX visit_transcript_speaker_roles_audio
  ON visit_transcript_speaker_roles(audio_id, transcript_version, speaker_label, version);
CREATE TRIGGER visit_transcript_speaker_roles_append_only_update BEFORE UPDATE ON visit_transcript_speaker_roles
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER visit_transcript_speaker_roles_append_only_delete BEFORE DELETE ON visit_transcript_speaker_roles
BEGIN SELECT RAISE(ABORT, 'append_only'); END;

CREATE TABLE visit_transcript_segment_speakers (
  override_id INTEGER PRIMARY KEY,
  audio_id INTEGER NOT NULL REFERENCES visit_audio(audio_id),
  visit_id INTEGER NOT NULL REFERENCES visits(visit_id),
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  transcript_version INTEGER NOT NULL CHECK (transcript_version > 0),
  segment_n INTEGER NOT NULL CHECK (segment_n >= 0),
  char_start INTEGER NOT NULL CHECK (char_start >= 0),
  char_end INTEGER NOT NULL CHECK (char_end > char_start),
  speaker_label TEXT NOT NULL DEFAULT '' CHECK (length(speaker_label) <= 32),
  role TEXT NOT NULL CHECK (role IN (
    'patient', 'family', 'pharmacist', 'physician', 'nurse', 'caregiver', 'other', 'unknown', 'cleared'
  )),
  display_name TEXT NOT NULL DEFAULT '' CHECK (length(display_name) <= 40),
  subject_role TEXT NOT NULL DEFAULT 'unknown' CHECK (subject_role IN (
    'patient', 'family', 'staff', 'other', 'unknown'
  )),
  certainty TEXT NOT NULL DEFAULT 'direct' CHECK (certainty IN ('direct', 'reported', 'unknown')),
  operation_id TEXT NOT NULL UNIQUE CHECK (length(operation_id) BETWEEN 8 AND 80),
  version INTEGER NOT NULL CHECK (version > 0),
  actor INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL,
  UNIQUE (audio_id, transcript_version, segment_n, version),
  CHECK (role <> 'cleared' OR (display_name = '' AND speaker_label = ''))
);
CREATE INDEX visit_transcript_segment_speakers_audio
  ON visit_transcript_segment_speakers(audio_id, transcript_version, segment_n, override_id);
CREATE TRIGGER visit_transcript_segment_speakers_append_only_update BEFORE UPDATE ON visit_transcript_segment_speakers
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER visit_transcript_segment_speakers_append_only_delete BEFORE DELETE ON visit_transcript_segment_speakers
BEGIN SELECT RAISE(ABORT, 'append_only'); END;

CREATE TABLE visit_transcript_corrections (
  correction_id INTEGER PRIMARY KEY,
  audio_id INTEGER NOT NULL REFERENCES visit_audio(audio_id),
  visit_id INTEGER NOT NULL REFERENCES visits(visit_id),
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  transcript_version INTEGER NOT NULL CHECK (transcript_version > 0),
  segment_n INTEGER NOT NULL CHECK (segment_n >= 0),
  char_start INTEGER NOT NULL CHECK (char_start >= 0),
  char_end INTEGER NOT NULL CHECK (char_end > char_start),
  original_digest TEXT NOT NULL CHECK (length(original_digest) = 64),
  action TEXT NOT NULL CHECK (action IN ('correct', 'revert', 'inaudible', 'needs_check')),
  corrected_text TEXT NOT NULL DEFAULT '' CHECK (length(corrected_text) <= 500),
  reverts_correction_id INTEGER REFERENCES visit_transcript_corrections(correction_id),
  heard_audio INTEGER NOT NULL DEFAULT 0 CHECK (heard_audio IN (0, 1)),
  operation_id TEXT NOT NULL UNIQUE CHECK (length(operation_id) BETWEEN 8 AND 80),
  version INTEGER NOT NULL CHECK (version > 0),
  actor INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL,
  UNIQUE (audio_id, transcript_version, segment_n, version),
  CHECK ((action = 'revert') = (reverts_correction_id IS NOT NULL)),
  CHECK (action = 'correct' OR corrected_text = '')
);
CREATE INDEX visit_transcript_corrections_audio
  ON visit_transcript_corrections(audio_id, transcript_version, segment_n, correction_id);
CREATE TRIGGER visit_transcript_corrections_append_only_update BEFORE UPDATE ON visit_transcript_corrections
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER visit_transcript_corrections_append_only_delete BEFORE DELETE ON visit_transcript_corrections
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
