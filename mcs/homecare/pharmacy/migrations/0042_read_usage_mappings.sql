-- #1429: the office's mapping from a usage text read off a medication-notebook code to an official usage.
-- One way: a ledger with this migration is refused by the code before it; going back means restoring a backup.
-- Only a new table: nothing existing is rewritten. Only a person's choice makes a row, never a guess.
-- Removing keeps the row (removed_at); choosing the same text again clears it.
CREATE TABLE pharmacy_read_usage_mappings (
  mapping_id INTEGER PRIMARY KEY,
  -- The usage text exactly as the code carried it (table 3-23 用法名称, at most 100 bytes there).
  source_text TEXT NOT NULL UNIQUE CHECK (length(source_text) BETWEEN 1 AND 100),
  usage_code TEXT NOT NULL CHECK (length(usage_code) = 16),
  usage_name TEXT NOT NULL CHECK (length(trim(usage_name)) BETWEEN 1 AND 150),
  -- The usage master edition the person chose from; a row of another edition is not applied until chosen again.
  edition TEXT NOT NULL,
  chosen_at REAL NOT NULL,
  chosen_by INTEGER NOT NULL REFERENCES staff(staff_id),
  removed_at REAL,
  removed_by INTEGER REFERENCES staff(staff_id),
  version INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
