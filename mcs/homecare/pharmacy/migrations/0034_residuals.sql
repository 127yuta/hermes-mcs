CREATE TABLE pharmacy_residual_checks (
  visit_id INTEGER PRIMARY KEY REFERENCES visits(visit_id),
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  state TEXT NOT NULL CHECK(state IN ('unchecked','none')),
  actor_staff_id INTEGER NOT NULL REFERENCES staff(staff_id),
  version INTEGER NOT NULL DEFAULT 1, created_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE INDEX pharmacy_residual_checks_patient ON pharmacy_residual_checks(patient_id,visit_id);
CREATE TABLE pharmacy_residual_items (
  item_key INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  visit_id INTEGER REFERENCES visits(visit_id),
  drug_name TEXT NOT NULL CHECK(length(trim(drug_name)) BETWEEN 1 AND 180),
  code_system TEXT NOT NULL DEFAULT '', drug_code TEXT NOT NULL DEFAULT '',
  quantity REAL CHECK(quantity BETWEEN 0 AND 9999),
  unit TEXT NOT NULL DEFAULT '' CHECK(length(unit)<=18),
  reason TEXT NOT NULL DEFAULT '', storage TEXT NOT NULL DEFAULT '', appearance TEXT NOT NULL DEFAULT '',
  action TEXT NOT NULL DEFAULT 'unknown' CHECK(action IN ('unknown','continue','adjust','return','disposal_consult','take_back')),
  reuse INTEGER NOT NULL DEFAULT 0 CHECK(reuse IN (0,1)),
  taken_at TEXT, taken_by INTEGER REFERENCES staff(staff_id), taken_quantity REAL CHECK(taken_quantity>0),
  disposition TEXT NOT NULL DEFAULT '', disposition_to TEXT NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT '', removed INTEGER NOT NULL DEFAULT 0 CHECK(removed IN (0,1)),
  actor_staff_id INTEGER NOT NULL REFERENCES staff(staff_id),
  version INTEGER NOT NULL DEFAULT 1, created_at REAL NOT NULL, updated_at REAL NOT NULL,
  CHECK((drug_code='')=(code_system='')),
  CHECK(quantity IS NULL OR unit<>''),
  CHECK((taken_at IS NULL AND taken_by IS NULL AND taken_quantity IS NULL AND disposition='' AND disposition_to='')
     OR (taken_at IS NOT NULL AND taken_by IS NOT NULL AND taken_quantity IS NOT NULL AND quantity IS NOT NULL
         AND taken_quantity<=quantity AND disposition IN ('returned_to','disposed','kept_at_office') AND disposition_to<>''))
);
CREATE INDEX pharmacy_residual_items_patient ON pharmacy_residual_items(patient_id,item_key);
CREATE UNIQUE INDEX pharmacy_residual_items_drug ON pharmacy_residual_items(visit_id,code_system,
  CASE WHEN drug_code='' THEN drug_name ELSE drug_code END) WHERE removed=0 AND visit_id IS NOT NULL;
CREATE TRIGGER pharmacy_residual_checks_patient_INSERT BEFORE INSERT ON pharmacy_residual_checks
WHEN NEW.visit_id IS NOT NULL AND NEW.patient_id IS NOT (SELECT patient_id FROM visits WHERE visit_id=NEW.visit_id)
BEGIN SELECT RAISE(ABORT,'patient_mismatch'); END;
CREATE TRIGGER pharmacy_residual_checks_patient_UPDATE BEFORE UPDATE ON pharmacy_residual_checks
WHEN NEW.visit_id IS NOT NULL AND NEW.patient_id IS NOT (SELECT patient_id FROM visits WHERE visit_id=NEW.visit_id)
BEGIN SELECT RAISE(ABORT,'patient_mismatch'); END;
CREATE TRIGGER pharmacy_residual_items_patient_INSERT BEFORE INSERT ON pharmacy_residual_items
WHEN NEW.visit_id IS NOT NULL AND NEW.patient_id IS NOT (SELECT patient_id FROM visits WHERE visit_id=NEW.visit_id)
BEGIN SELECT RAISE(ABORT,'patient_mismatch'); END;
CREATE TRIGGER pharmacy_residual_items_patient_UPDATE BEFORE UPDATE ON pharmacy_residual_items
WHEN NEW.visit_id IS NOT NULL AND NEW.patient_id IS NOT (SELECT patient_id FROM visits WHERE visit_id=NEW.visit_id)
BEGIN SELECT RAISE(ABORT,'patient_mismatch'); END;
