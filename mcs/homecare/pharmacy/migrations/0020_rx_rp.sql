-- #1084: prescriptions in rps (剤) with counts, totals, routes, preparation groups and mixes.
-- One way: a ledger with this migration is refused by the code before it; going back means restoring a backup.
-- Only new columns and new tables: existing rows are never rewritten. Enumerations are checked in Python
-- (pharmacy_rp), not in CHECK clauses, so a later change needs no table rebuild.
ALTER TABLE pharmacy_prescription_lines ADD COLUMN rp_no INTEGER CHECK (rp_no IS NULL OR rp_no BETWEEN 1 AND 60);
ALTER TABLE pharmacy_prescription_lines ADD COLUMN times INTEGER CHECK (times IS NULL OR times BETWEEN 1 AND 999);
ALTER TABLE pharmacy_prescription_lines ADD COLUMN total_quantity REAL CHECK (total_quantity IS NULL OR total_quantity > 0);
ALTER TABLE pharmacy_prescription_lines ADD COLUMN total_unit TEXT NOT NULL DEFAULT '' CHECK (length(total_unit) <= 10);
ALTER TABLE pharmacy_prescription_lines ADD COLUMN route TEXT NOT NULL DEFAULT '' CHECK (length(route) <= 20);
ALTER TABLE pharmacy_prescription_lines ADD COLUMN administration TEXT NOT NULL DEFAULT '' CHECK (length(administration) <= 100);
ALTER TABLE pharmacy_prescription_lines ADD COLUMN mix_no INTEGER CHECK (mix_no IS NULL OR mix_no BETWEEN 1 AND 20);
ALTER TABLE pharmacy_prescription_lines ADD COLUMN pack_exclusion TEXT NOT NULL DEFAULT '' CHECK (length(pack_exclusion) <= 20);
ALTER TABLE pharmacy_prescription_lines ADD COLUMN pack_exclusion_note TEXT NOT NULL DEFAULT ''
  CHECK (length(pack_exclusion_note) <= 100);
ALTER TABLE pharmacy_prescription_lines ADD COLUMN kind_source TEXT NOT NULL DEFAULT '' CHECK (length(kind_source) <= 10);

-- Members point at a line by its position without a foreign key: the lines are deleted and inserted again on
-- every save. The server checks that each position exists.
CREATE TABLE pharmacy_prescription_prep_groups (
  prescription_id INTEGER NOT NULL REFERENCES pharmacy_prescriptions(prescription_id),
  group_no INTEGER NOT NULL CHECK (group_no BETWEEN 1 AND 20),
  kind TEXT NOT NULL CHECK (length(kind) BETWEEN 1 AND 20),
  label TEXT NOT NULL DEFAULT '' CHECK (length(label) <= 20),
  timings TEXT NOT NULL DEFAULT '[]' CHECK (substr(timings, 1, 1) = '['),
  note TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 100),
  PRIMARY KEY (prescription_id, group_no)
);
CREATE TABLE pharmacy_prescription_prep_members (
  prescription_id INTEGER NOT NULL REFERENCES pharmacy_prescriptions(prescription_id),
  group_no INTEGER NOT NULL CHECK (group_no BETWEEN 1 AND 20),
  position INTEGER NOT NULL CHECK (position BETWEEN 1 AND 60),
  PRIMARY KEY (prescription_id, group_no, position)
);
CREATE TABLE pharmacy_prescription_mixes (
  prescription_id INTEGER NOT NULL REFERENCES pharmacy_prescriptions(prescription_id),
  mix_no INTEGER NOT NULL CHECK (mix_no BETWEEN 1 AND 20),
  rp_no INTEGER NOT NULL CHECK (rp_no BETWEEN 1 AND 60),
  ratio_text TEXT NOT NULL DEFAULT '' CHECK (length(ratio_text) <= 40),
  note TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 100),
  PRIMARY KEY (prescription_id, mix_no)
);
