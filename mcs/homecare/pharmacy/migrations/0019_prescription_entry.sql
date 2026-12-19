-- Reception is a local wall-clock minute. A blank method/kind leaves earlier records unclassified.
ALTER TABLE pharmacy_prescriptions ADD COLUMN received_at TEXT CHECK (received_at IS NULL OR
  (length(received_at) = 16 AND strftime('%Y-%m-%dT%H:%M', received_at) IS received_at AND substr(received_at, 12, 2) < '24'));
ALTER TABLE pharmacy_prescriptions ADD COLUMN entry_method TEXT NOT NULL DEFAULT ''
  CHECK (entry_method IN ('', 'manual', 'copy', 'import', 'read'));
ALTER TABLE pharmacy_prescriptions ADD COLUMN prescription_kind TEXT NOT NULL DEFAULT ''
  CHECK (prescription_kind IN ('', 'regular', 'temporary'));

-- SQLite cannot change the position constraint in place. Preserve the original key, codes and periods.
CREATE TABLE pharmacy_prescription_lines_new (
  prescription_id INTEGER NOT NULL REFERENCES pharmacy_prescriptions(prescription_id),
  position INTEGER NOT NULL CHECK (position BETWEEN 1 AND 60),
  drug_name TEXT NOT NULL CHECK (length(trim(drug_name)) BETWEEN 1 AND 100),
  code_system TEXT CHECK (code_system IS NULL OR length(code_system) BETWEEN 1 AND 20),
  drug_code TEXT CHECK (drug_code IS NULL OR length(drug_code) BETWEEN 1 AND 20),
  dose TEXT NOT NULL DEFAULT '' CHECK (length(dose) <= 60),
  usage TEXT NOT NULL DEFAULT '' CHECK (length(usage) <= 100),
  days INTEGER CHECK (days IS NULL OR days BETWEEN 1 AND 365),
  started_on TEXT CHECK (started_on IS NULL OR date(started_on) IS started_on),
  ended_on TEXT CHECK (ended_on IS NULL OR date(ended_on) IS ended_on),
  line_kind TEXT NOT NULL DEFAULT '' CHECK (line_kind IN ('', 'regular', 'prn', 'topical', 'injection', 'other')),
  timings TEXT NOT NULL DEFAULT '[]' CHECK (substr(timings, 1, 1) = '['),
  per_day INTEGER CHECK (per_day IS NULL OR per_day BETWEEN 1 AND 24),
  daily_quantity REAL CHECK (daily_quantity IS NULL OR daily_quantity > 0),
  quantity_unit TEXT NOT NULL DEFAULT '' CHECK (length(quantity_unit) <= 10),
  interval_days INTEGER CHECK (interval_days IS NULL OR interval_days BETWEEN 1 AND 31),
  usage_read TEXT NOT NULL DEFAULT '' CHECK (usage_read IN ('', 'manual', 'rule')),
  one_pack INTEGER CHECK (one_pack IS NULL OR one_pack = 1),
  mixing INTEGER CHECK (mixing IS NULL OR mixing = 1),
  comment TEXT NOT NULL DEFAULT '' CHECK (length(comment) <= 200),
  PRIMARY KEY (prescription_id, position),
  CHECK ((code_system IS NULL) = (drug_code IS NULL))
);
INSERT INTO pharmacy_prescription_lines_new (
  prescription_id, position, drug_name, code_system, drug_code, dose, usage, days, started_on, ended_on,
  line_kind, timings, per_day, daily_quantity, quantity_unit, interval_days, usage_read
)
SELECT prescription_id, position, drug_name, code_system, drug_code, dose, usage, days, started_on, ended_on,
       line_kind, timings, per_day, daily_quantity, quantity_unit, interval_days, usage_read
FROM pharmacy_prescription_lines;
DROP TABLE pharmacy_prescription_lines;
ALTER TABLE pharmacy_prescription_lines_new RENAME TO pharmacy_prescription_lines;
CREATE INDEX rx_lines_period ON pharmacy_prescription_lines(started_on, ended_on);
