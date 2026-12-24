-- 音声を消した後も、発言は訪問記録と同じ期間残す。
CREATE TABLE visit_transcripts (
  audio_id INTEGER PRIMARY KEY REFERENCES visit_audio(audio_id),
  version INTEGER NOT NULL DEFAULT 1 CHECK(version > 0),
  audio_version INTEGER NOT NULL,
  model_digest TEXT NOT NULL CHECK(length(model_digest)=64),
  state TEXT NOT NULL CHECK(state IN ('queued','running','ready','silent','failed','offsite_excluded')),
  segment_count INTEGER NOT NULL DEFAULT 0 CHECK(segment_count >= 0),
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  CHECK((state='ready')=(segment_count>0))
);
CREATE UNIQUE INDEX visit_transcripts_running ON visit_transcripts(state) WHERE state='running';
CREATE TABLE visit_transcript_segments (
  audio_id INTEGER NOT NULL REFERENCES visit_transcripts(audio_id),
  n INTEGER NOT NULL CHECK(n>=0),
  start_sample INTEGER NOT NULL CHECK(start_sample>=0),
  end_sample INTEGER NOT NULL CHECK(end_sample>start_sample),
  text TEXT NOT NULL CHECK(length(trim(text))>0),
  PRIMARY KEY(audio_id,n)
);
