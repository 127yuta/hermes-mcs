-- One current profile per patient. patients.version guards the entire edit.
-- The audit log retains earlier values, including explicit clears.
CREATE TABLE patient_profiles (
    patient_id INTEGER PRIMARY KEY REFERENCES patients(patient_id),
    values_json TEXT NOT NULL CHECK (json_valid(values_json) AND json_type(values_json) = 'object'
                                     AND length(CAST(values_json AS BLOB)) BETWEEN 2 AND 65536)
);
