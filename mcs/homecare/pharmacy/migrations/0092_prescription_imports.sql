CREATE TABLE pharmacy_prescription_imports (
  link_id INTEGER PRIMARY KEY,
  prescription_id INTEGER NOT NULL,
  record_ref TEXT NOT NULL,
  reflection_kind TEXT NOT NULL CHECK (reflection_kind IN ('create', 'correction')),
  idempotency_key TEXT NOT NULL UNIQUE,
  created_at REAL NOT NULL
);
CREATE INDEX rx_imports_rx ON pharmacy_prescription_imports(prescription_id);
