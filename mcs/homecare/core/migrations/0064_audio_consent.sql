-- 訪問の会話を録音することの同意（#1421）。患者ごとに行を足すだけで、最新の行（version が最大）が効く。
-- recording は録音の同意、cloud_text は外の事業者へ文字を送ることの同意で、別々に人が選ぶ。
-- 取り消しは recording='revoked' の行を足して表し、revoked_on に取り消した日を持つ。
CREATE TABLE audio_consents (
  consent_id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  version INTEGER NOT NULL CHECK (version >= 1),
  explained_on TEXT NOT NULL CHECK (date(explained_on) IS explained_on),
  recipient TEXT NOT NULL CHECK (recipient IN ('self', 'family', 'other')),
  recording TEXT NOT NULL CHECK (recording IN ('agreed', 'declined', 'revoked')),
  cloud_text TEXT NOT NULL DEFAULT 'unset' CHECK (cloud_text IN ('unset', 'agreed', 'declined')),
  revoked_on TEXT CHECK (revoked_on IS NULL OR date(revoked_on) IS revoked_on),
  actor INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL,
  UNIQUE (patient_id, version),
  CHECK ((recording = 'revoked') = (revoked_on IS NOT NULL))
);
CREATE TRIGGER audio_consents_append_only_update BEFORE UPDATE ON audio_consents
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER audio_consents_append_only_delete BEFORE DELETE ON audio_consents
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
