-- 訪問録音の話者分離結果と発言内の話者区間（#1672）。既存の発言番号（visit_transcript_segments.n）を維持する。
-- 本人名・声紋・原音複製は保存せず、録音限りの仮ラベルと発言内範囲だけを保持する。
-- 保持期限は原音（visit_audio.delete_after）より長く残さない。消すときは論理削除と物理削除を分離して監査する。
CREATE TABLE visit_transcript_diarizations (
  diarization_id INTEGER PRIMARY KEY,
  audio_id INTEGER NOT NULL REFERENCES visit_audio(audio_id),
  transcript_version INTEGER NOT NULL CHECK (transcript_version > 0),
  diarization_version INTEGER NOT NULL CHECK (diarization_version > 0),
  config_digest TEXT NOT NULL CHECK (length(config_digest) = 64),
  state TEXT NOT NULL CHECK (state IN ('none', 'ready', 'failed', 'withdrawn', 'expired', 'offsite_excluded')),
  segment_count INTEGER NOT NULL DEFAULT 0 CHECK (segment_count >= 0),
  deleted_at REAL,
  deleted_reason TEXT CHECK (deleted_reason IS NULL OR deleted_reason IN (
    'revoked', 'diarization_revoked', 'refused', 'expired', 'visit_cancelled', 'offsite_excluded'
  )),
  purged_at REAL,
  version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  UNIQUE (audio_id, transcript_version, diarization_version),
  CHECK ((deleted_at IS NULL) = (deleted_reason IS NULL)),
  CHECK (purged_at IS NULL OR deleted_at IS NOT NULL),
  CHECK (state NOT IN ('withdrawn', 'expired') OR deleted_at IS NOT NULL),
  CHECK (state <> 'ready' OR deleted_at IS NULL)
);
CREATE INDEX visit_transcript_diarizations_audio
  ON visit_transcript_diarizations(audio_id, transcript_version, diarization_version);
CREATE INDEX visit_transcript_diarizations_unpurged
  ON visit_transcript_diarizations(diarization_id)
  WHERE deleted_at IS NOT NULL AND purged_at IS NULL;

CREATE TABLE visit_transcript_speaker_spans (
  span_id INTEGER PRIMARY KEY,
  diarization_id INTEGER NOT NULL REFERENCES visit_transcript_diarizations(diarization_id),
  audio_id INTEGER NOT NULL REFERENCES visit_audio(audio_id),
  segment_n INTEGER NOT NULL CHECK (segment_n >= 0),
  char_start INTEGER NOT NULL CHECK (char_start >= 0),
  char_end INTEGER NOT NULL CHECK (char_end > char_start),
  start_sample INTEGER NOT NULL CHECK (start_sample >= 0),
  end_sample INTEGER NOT NULL CHECK (end_sample > start_sample),
  speaker_label TEXT NOT NULL CHECK (length(speaker_label) BETWEEN 1 AND 32),
  kind TEXT NOT NULL CHECK (kind IN ('single', 'overlap', 'unknown')),
  candidates_json TEXT NOT NULL CHECK (json_valid(candidates_json) AND json_type(candidates_json) = 'array'),
  confidence REAL CHECK (confidence IS NULL OR (confidence >= 0.0 AND confidence <= 1.0))
);
CREATE INDEX visit_transcript_speaker_spans_lookup
  ON visit_transcript_speaker_spans(diarization_id, segment_n, char_start);
CREATE INDEX visit_transcript_speaker_spans_audio
  ON visit_transcript_speaker_spans(audio_id, segment_n);
