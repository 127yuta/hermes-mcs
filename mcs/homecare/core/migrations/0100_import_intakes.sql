-- File intake from external systems (#632): batches are what arrived, records what is in them.
CREATE TABLE import_batches (
  batch_id INTEGER PRIMARY KEY,
  source TEXT NOT NULL CHECK (length(source) BETWEEN 1 AND 60),
  filename TEXT NOT NULL DEFAULT '' CHECK (length(filename) <= 200),
  content_hash TEXT NOT NULL CHECK (length(content_hash) BETWEEN 1 AND 80),
  byte_size INTEGER NOT NULL CHECK (byte_size >= 0),
  parser TEXT NOT NULL DEFAULT '' CHECK (length(parser) <= 80),
  record_count INTEGER NOT NULL DEFAULT 0,
  duplicate_count INTEGER NOT NULL DEFAULT 0,
  state TEXT NOT NULL CHECK (state IN ('parsed', 'held', 'invalid')),
  hold_reason TEXT NOT NULL DEFAULT '' CHECK (length(hold_reason) <= 200),
  received_at REAL NOT NULL,
  UNIQUE (source, content_hash)
);
CREATE INDEX import_batches_state ON import_batches(state, received_at);

CREATE TABLE import_records (
  record_id INTEGER PRIMARY KEY,
  batch_id INTEGER NOT NULL REFERENCES import_batches(batch_id),
  source TEXT NOT NULL,
  record_key TEXT NOT NULL CHECK (length(record_key) BETWEEN 1 AND 120),
  external_number TEXT NOT NULL DEFAULT '' CHECK (length(external_number) <= 60),
  clue_name TEXT NOT NULL DEFAULT '' CHECK (length(clue_name) <= 60),
  clue_kana TEXT NOT NULL DEFAULT '' CHECK (length(clue_kana) <= 60),
  clue_birth_date TEXT CHECK (clue_birth_date IS NULL OR clue_birth_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
  payload_json TEXT NOT NULL DEFAULT '{}',
  state TEXT NOT NULL CHECK (state IN ('unmatched', 'ready', 'reflected', 'unimportable', 'superseded')),
  patient_id INTEGER REFERENCES patients(patient_id),
  note TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 200),
  version INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL, updated_at REAL NOT NULL,
  UNIQUE (source, record_key)
);
CREATE INDEX import_records_state ON import_records(source, state);
CREATE INDEX import_records_number ON import_records(source, external_number);
CREATE INDEX import_records_batch ON import_records(batch_id);
