-- Two drugs a pharmacist joined as one continued drug on the patient's timeline (#1425). Products of different
-- brands or strengths stay separate rows until a person joins them; nothing is joined by guess.
-- A row is never edited in place or deleted: removing a join marks the row, as with the supply adjustments.
-- One way: a ledger with this migration is refused by the code before it; going back means restoring a backup.
-- a and b are stored in a fixed order (pharmacy_drug_links.key_of), so one pair has one spelling.
CREATE TABLE pharmacy_drug_links (
  link_id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  -- The drug as the line spelled it at write time. A coded drug is identified by its code system and code,
  -- an uncoded legacy line by its name; the name of a coded drug is kept for the list of joins only.
  a_name TEXT NOT NULL CHECK (length(trim(a_name)) BETWEEN 1 AND 180),
  a_code_system TEXT NOT NULL DEFAULT '' CHECK (length(a_code_system) <= 20),
  a_code TEXT NOT NULL DEFAULT '' CHECK (length(a_code) <= 20),
  b_name TEXT NOT NULL CHECK (length(trim(b_name)) BETWEEN 1 AND 180),
  b_code_system TEXT NOT NULL DEFAULT '' CHECK (length(b_code_system) <= 20),
  b_code TEXT NOT NULL DEFAULT '' CHECK (length(b_code) <= 20),
  created_by INTEGER NOT NULL REFERENCES staff(staff_id),
  cancelled_at REAL,
  cancelled_by INTEGER REFERENCES staff(staff_id),
  version INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  CHECK ((cancelled_at IS NULL) = (cancelled_by IS NULL))
);
CREATE INDEX pharmacy_drug_links_patient ON pharmacy_drug_links(patient_id);
-- One live join per pair: the writer checks first, this keeps a race from storing the pair twice.
CREATE UNIQUE INDEX pharmacy_drug_links_live_pair ON pharmacy_drug_links(
  patient_id, a_code_system, a_code, CASE WHEN a_code = '' THEN a_name ELSE '' END,
  b_code_system, b_code, CASE WHEN b_code = '' THEN b_name ELSE '' END) WHERE cancelled_at IS NULL;
