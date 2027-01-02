-- 録音中の機能を説明したかを同意の行に持つ（#2093、所有者の決定 2027-01-02）。
-- 1 は、その行の同意を取るときに説明したと分かる場合だけ。既存の行は 0（説明していない・不明）のままで読み替えない。
-- 同意しない・取り消しの行は説明範囲を持たない。
ALTER TABLE audio_consents ADD COLUMN live_preview_explained INTEGER NOT NULL DEFAULT 0
  CHECK (live_preview_explained IN (0, 1) AND (live_preview_explained = 0 OR recording = 'agreed'));
ALTER TABLE audio_diarization_consents ADD COLUMN live_speaker_explained INTEGER NOT NULL DEFAULT 0
  CHECK (live_speaker_explained IN (0, 1) AND (live_speaker_explained = 0 OR decision = 'agreed'));
