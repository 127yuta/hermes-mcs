-- Rebuildable index over a hearing span. No quotes, names, prompts or generated prose.
CREATE TABLE pharmacy_hearing_indexes (
    fact_id INTEGER PRIMARY KEY REFERENCES pharmacy_hearing_facts(fact_id),
    revision TEXT NOT NULL CHECK (length(revision)=64),
    request INTEGER NOT NULL UNIQUE REFERENCES audit_events(event_id),
    attempt INTEGER NOT NULL CHECK (attempt BETWEEN 1 AND 2),
    state TEXT NOT NULL CHECK (state IN ('running','done','failed','stale')),
    indices TEXT NOT NULL CHECK (json_valid(indices) AND json_type(indices)='array'),
    updated_at REAL NOT NULL,
    CHECK (state='done' OR indices='[]')
);
CREATE INDEX pharmacy_hearing_indexes_running ON pharmacy_hearing_indexes(updated_at) WHERE state='running';
