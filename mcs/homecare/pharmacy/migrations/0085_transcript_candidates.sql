-- 訪問会話から抽出した確認候補（約束・質問・申告の違い・確認事項）の採否を追記専用で記録する（#1707）。
CREATE TABLE pharmacy_transcript_candidate_decisions (
  decision_id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  visit_id INTEGER NOT NULL REFERENCES visits(visit_id),
  audio_id INTEGER NOT NULL REFERENCES visit_audio(audio_id),
  transcript_version INTEGER NOT NULL CHECK (transcript_version > 0),
  candidate_digest TEXT NOT NULL CHECK (length(candidate_digest) = 64),
  candidate_kind TEXT NOT NULL CHECK (candidate_kind IN ('promise','question','claim_diff','check_item')),
  segment_n INTEGER NOT NULL CHECK (segment_n >= 0),
  char_start INTEGER NOT NULL CHECK (char_start >= 0),
  char_end INTEGER NOT NULL CHECK (char_end > char_start),
  decision TEXT NOT NULL CHECK (decision IN ('adopt','adjust_range','defer','reject')),
  adjusted_start INTEGER CHECK (adjusted_start IS NULL OR adjusted_start >= 0),
  adjusted_end INTEGER CHECK (adjusted_end IS NULL OR adjusted_end > adjusted_start),
  existing_target_kind TEXT NOT NULL DEFAULT '',
  existing_target_id INTEGER CHECK (existing_target_id IS NULL OR existing_target_id > 0),
  hold_reason TEXT NOT NULL DEFAULT '' CHECK (length(hold_reason) <= 200),
  operation_id TEXT NOT NULL UNIQUE CHECK (length(operation_id) BETWEEN 8 AND 80),
  actor INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL,
  CHECK ((adjusted_start IS NULL) = (adjusted_end IS NULL)),
  CHECK (decision <> 'adjust_range' OR (adjusted_start IS NOT NULL AND adjusted_end IS NOT NULL)),
  CHECK (existing_target_id IS NULL OR existing_target_kind <> '')
);
CREATE INDEX pharmacy_transcript_candidate_decisions_audio
  ON pharmacy_transcript_candidate_decisions(patient_id, visit_id, audio_id, transcript_version);
CREATE INDEX pharmacy_transcript_candidate_decisions_digest
  ON pharmacy_transcript_candidate_decisions(patient_id, audio_id, transcript_version, candidate_digest, decision_id);
CREATE TRIGGER pharmacy_transcript_candidate_decisions_append_only_update
  BEFORE UPDATE ON pharmacy_transcript_candidate_decisions
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER pharmacy_transcript_candidate_decisions_append_only_delete
  BEFORE DELETE ON pharmacy_transcript_candidate_decisions
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
