CREATE TABLE file_texts (
    text_id INTEGER PRIMARY KEY,
    file_id INTEGER NOT NULL REFERENCES patient_files(file_id),
    page INTEGER NOT NULL,
    text TEXT,
    text_hash TEXT,
    tables_unrecovered INTEGER NOT NULL DEFAULT 0,
    runtime_version TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'done', 'failed', 'out_of_scope')),
    failure_code TEXT,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    UNIQUE(file_id, page, runtime_version)
);
CREATE INDEX idx_file_texts_file ON file_texts(file_id, page);
