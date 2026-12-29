-- 訪問中の「ここに印」（#1691）と、職員ごとの文字起こし確認再開状態（#1692）。
-- visit_audio_marks は追記専用（APPEND_ONLY）で、原音複製や会話本文は保存せず visit_audio の権限・保持に従属する。
-- visit_transcript_reviews は職員・録音・文字版単位の確認状態（MUTABLE_ROOT）で、訪問記録の確定とは分離する。
CREATE TABLE visit_audio_marks (
  mark_id INTEGER PRIMARY KEY,
  audio_id INTEGER NOT NULL REFERENCES visit_audio(audio_id),
  visit_id INTEGER NOT NULL REFERENCES visits(visit_id),
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  sample_offset INTEGER NOT NULL CHECK (sample_offset >= 0),
  received_samples INTEGER NOT NULL CHECK (received_samples >= 0),
  client_seq INTEGER CHECK (client_seq IS NULL OR client_seq >= 0),
  operation_id TEXT NOT NULL UNIQUE CHECK (length(operation_id) BETWEEN 8 AND 80),
  label TEXT NOT NULL DEFAULT '' CHECK (length(label) <= 40),
  actor INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL
);
CREATE INDEX visit_audio_marks_audio
  ON visit_audio_marks(audio_id, sample_offset, mark_id);
CREATE INDEX visit_audio_marks_visit
  ON visit_audio_marks(visit_id, audio_id, mark_id);
CREATE TRIGGER visit_audio_marks_append_only_update BEFORE UPDATE ON visit_audio_marks
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER visit_audio_marks_append_only_delete BEFORE DELETE ON visit_audio_marks
BEGIN SELECT RAISE(ABORT, 'append_only'); END;

CREATE TABLE visit_transcript_reviews (
  review_id INTEGER PRIMARY KEY,
  staff_id INTEGER NOT NULL REFERENCES staff(staff_id),
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  visit_id INTEGER NOT NULL REFERENCES visits(visit_id),
  audio_id INTEGER NOT NULL REFERENCES visit_audio(audio_id),
  transcript_version INTEGER NOT NULL CHECK (transcript_version > 0),
  state TEXT NOT NULL CHECK (state IN ('unreviewed', 'reviewed', 'unused', 'deferred')),
  last_segment_n INTEGER CHECK (last_segment_n IS NULL OR last_segment_n >= 0),
  last_mark_id INTEGER REFERENCES visit_audio_marks(mark_id),
  version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  UNIQUE (staff_id, audio_id, transcript_version)
);
CREATE INDEX visit_transcript_reviews_staff
  ON visit_transcript_reviews(staff_id, visit_id, audio_id);
CREATE INDEX visit_transcript_reviews_visit
  ON visit_transcript_reviews(visit_id, audio_id);
