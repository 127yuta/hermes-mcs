-- Rebuildable indexes into the current visit sheet. Never store quotes, prompts or model text.
CREATE TABLE pharmacy_brief_digests (
    patient_id INTEGER PRIMARY KEY REFERENCES patients(patient_id),
    visit_id INTEGER NOT NULL REFERENCES visits(visit_id),
    revision TEXT NOT NULL CHECK (length(revision)=64),
    request INTEGER NOT NULL REFERENCES audit_events(event_id),
    attempt INTEGER NOT NULL CHECK (attempt BETWEEN 1 AND 2),
    state TEXT NOT NULL CHECK (state IN ('running','done','failed')),
    groups_json TEXT NOT NULL CHECK (json_valid(groups_json) AND json_type(groups_json)='array'),
    updated_at REAL NOT NULL
);
CREATE INDEX pharmacy_brief_digests_visit ON pharmacy_brief_digests(visit_id);
