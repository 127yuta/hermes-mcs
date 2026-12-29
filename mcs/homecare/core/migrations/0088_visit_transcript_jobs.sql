-- 停止済み訪問録音の v2 構成固定ジョブ状態（#1674）。
-- 受付時の録音版・同意世代・承認済み構成指紋・フォールバック構成指紋・試行回数を固定し、
-- 資源待ち（deferred）と処理失敗（failed）および話者分離状態（diarization_state）を分離して追跡する。
-- 会話本文・声の特徴量・本人名・ファイルパスは一切保存しない。
CREATE TABLE visit_transcript_jobs (
  audio_id INTEGER PRIMARY KEY REFERENCES visit_transcripts(audio_id),
  audio_version INTEGER NOT NULL CHECK (audio_version > 0),
  recording_consent_id INTEGER NOT NULL CHECK (recording_consent_id > 0),
  diarization_consent_id INTEGER CHECK (diarization_consent_id IS NULL OR diarization_consent_id > 0),
  config_digest TEXT NOT NULL CHECK (length(config_digest) = 64),
  diarizer_mode TEXT NOT NULL CHECK (diarizer_mode IN ('none', 'pyannote_local', 'fluidaudio_diarizer')),
  fallback_none_config_digest TEXT CHECK (fallback_none_config_digest IS NULL OR length(fallback_none_config_digest) = 64),
  attempt INTEGER NOT NULL DEFAULT 1 CHECK (attempt > 0),
  failure_count INTEGER NOT NULL DEFAULT 0 CHECK (failure_count >= 0),
  defer_count INTEGER NOT NULL DEFAULT 0 CHECK (defer_count >= 0),
  deferred_reason TEXT,
  next_attempt_at REAL,
  stage TEXT NOT NULL DEFAULT 'queued' CHECK (stage IN (
    'queued', 'diarize', 'asr', 'align', 'merge', 'saving', 'done', 'deferred', 'failed'
  )),
  diarization_state TEXT NOT NULL DEFAULT 'not_run' CHECK (diarization_state IN (
    'not_run', 'ready', 'failed', 'withdrawn', 'unknown', 'none'
  )),
  has_gap INTEGER NOT NULL DEFAULT 0 CHECK (has_gap IN (0, 1)),
  updated_at REAL NOT NULL
);
CREATE INDEX visit_transcript_jobs_schedule
  ON visit_transcript_jobs(stage, next_attempt_at, audio_id);
