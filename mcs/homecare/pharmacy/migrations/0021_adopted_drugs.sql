-- #1084: the office's adopted drugs, put first among a prescription line's candidates.
-- One way: a ledger with this migration is refused by the code before it; going back means restoring a backup.
-- Only a new table: nothing existing is rewritten. Removing keeps the row (removed_at), adopting again clears it.
CREATE TABLE pharmacy_adopted_drugs (
  adopted_id INTEGER PRIMARY KEY,
  code_system TEXT NOT NULL,
  drug_code TEXT NOT NULL,
  -- The product name when adopted, kept for a drug that later leaves the medicine master.
  name TEXT NOT NULL CHECK (length(trim(name)) BETWEEN 1 AND 100),
  adopted_at REAL NOT NULL,
  adopted_by INTEGER NOT NULL REFERENCES staff(staff_id),
  removed_at REAL,
  removed_by INTEGER REFERENCES staff(staff_id),
  version INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  UNIQUE (code_system, drug_code)
);
