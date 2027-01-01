-- External-system patient numbers (#634): append-only link decisions and the held intake records awaiting matching.
CREATE TABLE patient_external_ids (
  row_id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  source TEXT NOT NULL CHECK (length(source) BETWEEN 1 AND 60),
  external_number TEXT NOT NULL CHECK (length(external_number) BETWEEN 1 AND 60),
  action TEXT NOT NULL CHECK (action IN ('link', 'unlink')),
  reason TEXT NOT NULL DEFAULT '' CHECK (length(reason) <= 200),
  actor_staff_id INTEGER NOT NULL REFERENCES staff(staff_id),
  at REAL NOT NULL
);
CREATE INDEX patient_external_ids_number ON patient_external_ids(source, external_number, row_id);
CREATE INDEX patient_external_ids_patient ON patient_external_ids(patient_id, row_id);
CREATE TRIGGER patient_external_ids_append_only_update BEFORE UPDATE ON patient_external_ids
BEGIN SELECT RAISE(ABORT, 'patient_external_ids is append-only'); END;
CREATE TRIGGER patient_external_ids_append_only_delete BEFORE DELETE ON patient_external_ids
BEGIN SELECT RAISE(ABORT, 'patient_external_ids is append-only'); END;

CREATE TABLE external_patient_intakes (
  intake_id INTEGER PRIMARY KEY,
  source TEXT NOT NULL CHECK (length(source) BETWEEN 1 AND 60),
  external_number TEXT NOT NULL CHECK (length(external_number) BETWEEN 1 AND 60),
  payload_key TEXT NOT NULL DEFAULT '' CHECK (length(payload_key) <= 120),
  name TEXT NOT NULL DEFAULT '' CHECK (length(name) <= 60),
  kana TEXT NOT NULL DEFAULT '' CHECK (length(kana) <= 60),
  birth_date TEXT CHECK (birth_date IS NULL OR birth_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
  state TEXT NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'resolved', 'dismissed')),
  resolved_patient_id INTEGER REFERENCES patients(patient_id),
  note TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 200),
  version INTEGER NOT NULL DEFAULT 1,
  created_by INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE INDEX external_patient_intakes_number ON external_patient_intakes(source, external_number, state);
CREATE INDEX external_patient_intakes_payload ON external_patient_intakes(source, payload_key);
