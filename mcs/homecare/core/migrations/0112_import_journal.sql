-- Apply-stage idempotency journal (#937): reception dedup is #632, this is crash-safe apply.
CREATE TABLE import_journal (
  journal_id INTEGER PRIMARY KEY,
  idempotency_key TEXT NOT NULL UNIQUE CHECK (length(idempotency_key) BETWEEN 1 AND 200),
  record_ref TEXT NOT NULL CHECK (length(record_ref) BETWEEN 1 AND 200),
  action TEXT NOT NULL CHECK (length(action) BETWEEN 1 AND 60),
  state TEXT NOT NULL CHECK (state IN ('received', 'applied', 'failed')),
  failure_code TEXT CHECK (failure_code IS NULL OR length(failure_code) <= 60),
  actor_source TEXT NOT NULL DEFAULT 'system' CHECK (length(actor_source) <= 60),
  attempts INTEGER NOT NULL DEFAULT 0,
  result_json TEXT NOT NULL DEFAULT '{}',
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX import_journal_state ON import_journal(state);
CREATE INDEX import_journal_record ON import_journal(record_ref);
