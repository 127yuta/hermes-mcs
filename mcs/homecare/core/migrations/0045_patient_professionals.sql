-- A staff-selected contact for one patient. This grants no staff access and
-- creates no organization-wide directory record or primary care assignment.
CREATE TABLE patient_professionals (
    professional_id INTEGER PRIMARY KEY,
    patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
    project_id INTEGER NOT NULL CHECK (project_id > 0),
    sender_id INTEGER NOT NULL CHECK (sender_id > 0),
    sender_type TEXT NOT NULL,
    name TEXT NOT NULL CHECK (length(trim(name)) > 0),
    profession TEXT NOT NULL,
    organization TEXT NOT NULL CHECK (length(trim(organization)) > 0),
    linked_by INTEGER NOT NULL REFERENCES staff(staff_id),
    linked_at REAL NOT NULL,
    ended_by INTEGER REFERENCES staff(staff_id),
    ended_at REAL,
    CHECK ((ended_at IS NULL) = (ended_by IS NULL))
);
CREATE UNIQUE INDEX patient_professional_active
    ON patient_professionals(patient_id,sender_id,sender_type,organization) WHERE ended_at IS NULL;
CREATE INDEX patient_professional_history ON patient_professionals(patient_id,professional_id);
