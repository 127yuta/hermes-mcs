-- 外部で発行済みの指示書の版（#2013）。追記専用: 各行は発行・確認・取消の出来事で、
-- 版の状態は出来事を畳んで読む。本文の複製は避け、原本は参照で指す。
CREATE TABLE clinic_instructions (
  row_id INTEGER PRIMARY KEY,
  series_id INTEGER NOT NULL,
  version_no INTEGER NOT NULL CHECK (version_no > 0),
  event TEXT NOT NULL CHECK (event IN ('issue','confirm','cancel')),
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  kind TEXT NOT NULL DEFAULT '' CHECK (kind = '' OR kind IN ('clinic.nursing','clinic.psychiatric','clinic.special','clinic.infusion')),
  issuer_name TEXT NOT NULL DEFAULT '' CHECK (length(issuer_name) <= 100),
  source_ref TEXT NOT NULL DEFAULT '' CHECK (length(source_ref) <= 200),
  issued_on TEXT NOT NULL DEFAULT '' CHECK (issued_on = '' OR issued_on GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
  valid_from TEXT NOT NULL DEFAULT '' CHECK (valid_from = '' OR valid_from GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
  valid_until TEXT NOT NULL DEFAULT '' CHECK (valid_until = '' OR valid_until GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
  supersedes_version INTEGER NOT NULL DEFAULT 0,
  cancel_reason TEXT NOT NULL DEFAULT '' CHECK (length(cancel_reason) <= 200),
  entered_by INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL
);
CREATE INDEX clinic_instructions_series ON clinic_instructions(series_id, version_no);
CREATE INDEX clinic_instructions_patient ON clinic_instructions(patient_id, series_id);
CREATE TRIGGER clinic_instructions_append_only_update BEFORE UPDATE ON clinic_instructions
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER clinic_instructions_append_only_delete BEFORE DELETE ON clinic_instructions
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
