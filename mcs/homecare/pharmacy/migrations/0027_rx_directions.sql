-- Electronic directions and per-drug doses are a pair. Rebuild to retain the narrower limits
-- on legacy entries. Preparation groups and mixes still refer to the original positions and rp numbers.
CREATE TABLE pharmacy_prescription_lines_new (
  prescription_id INTEGER NOT NULL REFERENCES pharmacy_prescriptions(prescription_id),
  position INTEGER NOT NULL CHECK (position BETWEEN 1 AND 60),
  drug_name TEXT NOT NULL CHECK (length(trim(drug_name)) BETWEEN 1 AND CASE WHEN direction IS NULL THEN 100 ELSE 180 END),
  code_system TEXT CHECK (code_system IS NULL OR length(code_system) BETWEEN 1 AND 20),
  drug_code TEXT CHECK (drug_code IS NULL OR length(drug_code) BETWEEN 1 AND 20),
  dose TEXT NOT NULL DEFAULT '' CHECK (length(dose) <= 60),
  usage TEXT NOT NULL DEFAULT '' CHECK (length(usage) <= CASE WHEN direction IS NULL THEN 100 ELSE 150 END),
  days INTEGER CHECK (days IS NULL OR days BETWEEN 1 AND CASE WHEN direction IS NULL THEN 365 ELSE 999 END),
  started_on TEXT CHECK (started_on IS NULL OR date(started_on) IS started_on),
  ended_on TEXT CHECK (ended_on IS NULL OR date(ended_on) IS ended_on),
  line_kind TEXT NOT NULL DEFAULT '' CHECK (line_kind IN ('', 'regular', 'prn', 'topical', 'injection', 'other')),
  timings TEXT NOT NULL DEFAULT '[]' CHECK (substr(timings, 1, 1) = '['),
  per_day INTEGER CHECK (per_day IS NULL OR per_day BETWEEN 1 AND CASE WHEN direction IS NULL THEN 24 ELSE 99 END),
  daily_quantity REAL CHECK (daily_quantity IS NULL OR daily_quantity > 0),
  quantity_unit TEXT NOT NULL DEFAULT '' CHECK (length(quantity_unit) <= CASE WHEN direction IS NULL THEN 10 ELSE 18 END),
  interval_days INTEGER CHECK (interval_days IS NULL OR interval_days BETWEEN 1 AND 31),
  usage_read TEXT NOT NULL DEFAULT '' CHECK (usage_read IN ('', 'manual', 'rule')),
  one_pack INTEGER CHECK (one_pack IS NULL OR one_pack = 1),
  mixing INTEGER CHECK (mixing IS NULL OR mixing = 1),
  comment TEXT NOT NULL DEFAULT '' CHECK (length(comment) <= 200),
  rp_no INTEGER CHECK (rp_no IS NULL OR rp_no BETWEEN 1 AND 60),
  times INTEGER CHECK (times IS NULL OR times BETWEEN 1 AND 999),
  total_quantity REAL CHECK (total_quantity IS NULL OR total_quantity > 0),
  total_unit TEXT NOT NULL DEFAULT '' CHECK (length(total_unit) <= CASE WHEN direction IS NULL THEN 10 ELSE 18 END),
  route TEXT NOT NULL DEFAULT '' CHECK (length(route) <= 20),
  administration TEXT NOT NULL DEFAULT '' CHECK (length(administration) <= 100),
  mix_no INTEGER CHECK (mix_no IS NULL OR mix_no BETWEEN 1 AND 20),
  pack_exclusion TEXT NOT NULL DEFAULT '' CHECK (length(pack_exclusion) <= 20),
  pack_exclusion_note TEXT NOT NULL DEFAULT ''
    CHECK (length(pack_exclusion_note) <= 100),
  kind_source TEXT NOT NULL DEFAULT '' CHECK (length(kind_source) <= 10),
  direction TEXT CHECK (direction IS NULL OR (typeof(direction) = 'text' AND instr(direction, char(0)) = 0
    AND CASE WHEN json_valid(direction) THEN json_type(direction) = 'object' ELSE 0 END)),
  dosage TEXT CHECK (dosage IS NULL OR (typeof(dosage) = 'text' AND instr(dosage, char(0)) = 0
    AND CASE WHEN json_valid(dosage) THEN json_type(dosage) = 'object' ELSE 0 END)),
  PRIMARY KEY (prescription_id, position),
  CHECK ((code_system IS NULL) = (drug_code IS NULL)),
  CHECK ((direction IS NULL) = (dosage IS NULL))
);
INSERT INTO pharmacy_prescription_lines_new (
  rowid, prescription_id, position, drug_name, code_system, drug_code, dose, usage, days, started_on, ended_on,
  line_kind, timings, per_day, daily_quantity, quantity_unit, interval_days, usage_read, one_pack, mixing, comment,
  rp_no, times, total_quantity, total_unit, route, administration, mix_no, pack_exclusion, pack_exclusion_note, kind_source
)
SELECT
  rowid, prescription_id, position, drug_name, code_system, drug_code, dose, usage, days, started_on, ended_on,
  line_kind, timings, per_day, daily_quantity, quantity_unit, interval_days, usage_read, one_pack, mixing, comment,
  rp_no, times, total_quantity, total_unit, route, administration, mix_no, pack_exclusion, pack_exclusion_note, kind_source
FROM pharmacy_prescription_lines;
DROP TABLE pharmacy_prescription_lines;
ALTER TABLE pharmacy_prescription_lines_new RENAME TO pharmacy_prescription_lines;
CREATE INDEX rx_lines_period ON pharmacy_prescription_lines(started_on, ended_on);
