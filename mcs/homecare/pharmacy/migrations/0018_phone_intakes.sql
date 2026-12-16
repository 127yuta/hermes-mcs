-- One request per intake. Editable answers keep their own history in audit_events.
CREATE TABLE pharmacy_phone_intakes (
    intake_id INTEGER PRIMARY KEY,
    patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
    values_json TEXT NOT NULL CHECK (json_valid(values_json) AND json_type(values_json) = 'object'
                                     AND length(CAST(values_json AS BLOB)) BETWEEN 3 AND 65536),
    created_by INTEGER NOT NULL REFERENCES staff(staff_id),
    updated_by INTEGER NOT NULL REFERENCES staff(staff_id),
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0)
);
CREATE INDEX pharmacy_phone_intakes_patient ON pharmacy_phone_intakes(patient_id, intake_id DESC);
