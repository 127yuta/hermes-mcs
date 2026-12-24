CREATE TABLE pharmacy_patient_prep_defaults (
    default_id INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
    revision INTEGER NOT NULL CHECK (revision >= 1),
    effective_on TEXT NOT NULL,
    reason TEXT NOT NULL CHECK (length(reason) <= 200 AND (revision = 1 OR length(trim(reason)) > 0)),
    values_json TEXT NOT NULL CHECK (json_valid(values_json)),
    actor_staff_id INTEGER NOT NULL REFERENCES staff(staff_id),
    at REAL NOT NULL,
    UNIQUE (patient_id, revision)
);
CREATE TRIGGER pharmacy_patient_prep_defaults_append_only_update BEFORE UPDATE ON pharmacy_patient_prep_defaults
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER pharmacy_patient_prep_defaults_append_only_delete BEFORE DELETE ON pharmacy_patient_prep_defaults
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
