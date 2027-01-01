-- 訪問録音の話者分離に対する独立した同意（#1671）。患者ごとに行を足すだけで、最新の行（version が最大）が効く。
-- 録音同意（audio_consents）とは別管理とし、進行中録音の consent_id を変えずに話者分離の可否と説明版を管理する。
-- 取り消しは decision='revoked' の行を足して表し、revoked_on に取り消した日を持つ。
CREATE TABLE audio_diarization_consents (
  diarization_consent_id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  version INTEGER NOT NULL CHECK (version > 0),
  explained_on TEXT NOT NULL CHECK (date(explained_on) IS explained_on),
  explanation_version TEXT NOT NULL CHECK (length(explanation_version) BETWEEN 1 AND 40),
  recipient TEXT NOT NULL CHECK (recipient IN ('self', 'family', 'other')),
  decision TEXT NOT NULL CHECK (decision IN ('agreed', 'declined', 'revoked')),
  revoked_on TEXT CHECK (revoked_on IS NULL OR (date(revoked_on) IS revoked_on AND revoked_on >= explained_on)),
  actor INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL,
  UNIQUE (patient_id, version),
  CHECK ((decision = 'revoked') = (revoked_on IS NOT NULL))
);
CREATE INDEX audio_diarization_consents_patient ON audio_diarization_consents(patient_id, version);
CREATE TRIGGER audio_diarization_consents_append_only_update BEFORE UPDATE ON audio_diarization_consents
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER audio_diarization_consents_append_only_delete BEFORE DELETE ON audio_diarization_consents
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
