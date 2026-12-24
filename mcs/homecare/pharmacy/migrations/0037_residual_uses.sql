CREATE TABLE pharmacy_residual_uses (
  use_id INTEGER PRIMARY KEY,
  item_key INTEGER NOT NULL REFERENCES pharmacy_residual_items(item_key),
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  prescription_id INTEGER NOT NULL REFERENCES pharmacy_prescriptions(prescription_id),
  prescription_version INTEGER NOT NULL CHECK(prescription_version>0),
  prescription_digest TEXT NOT NULL,
  line_no INTEGER NOT NULL CHECK(line_no>0),
  rp_no INTEGER,
  drug_system TEXT NOT NULL, drug_key TEXT NOT NULL,
  used_quantity REAL NOT NULL CHECK(used_quantity>0),
  suggested_days INTEGER CHECK(suggested_days>0),
  started_on TEXT, suggested_end TEXT,
  created_by INTEGER NOT NULL REFERENCES staff(staff_id),
  cancelled_at REAL, cancelled_by INTEGER REFERENCES staff(staff_id), reason TEXT NOT NULL DEFAULT '',
  version INTEGER NOT NULL DEFAULT 1, created_at REAL NOT NULL, updated_at REAL NOT NULL,
  CHECK((cancelled_at IS NULL)=(cancelled_by IS NULL)),
  CHECK(cancelled_at IS NULL OR length(trim(reason)) BETWEEN 1 AND 200)
);
CREATE UNIQUE INDEX pharmacy_residual_uses_active ON pharmacy_residual_uses(item_key,prescription_id)
  WHERE cancelled_at IS NULL;
CREATE UNIQUE INDEX pharmacy_residual_uses_drug ON pharmacy_residual_uses(prescription_id,drug_system,drug_key)
  WHERE cancelled_at IS NULL;
CREATE INDEX pharmacy_residual_uses_patient ON pharmacy_residual_uses(patient_id,item_key);
CREATE TRIGGER pharmacy_residual_uses_patient_INSERT BEFORE INSERT ON pharmacy_residual_uses
WHEN NEW.patient_id IS NOT (SELECT patient_id FROM pharmacy_residual_items WHERE item_key=NEW.item_key)
  OR NEW.patient_id IS NOT (SELECT patient_id FROM pharmacy_prescriptions WHERE prescription_id=NEW.prescription_id)
BEGIN SELECT RAISE(ABORT,'patient_mismatch'); END;
CREATE TRIGGER pharmacy_residual_uses_patient_UPDATE BEFORE UPDATE ON pharmacy_residual_uses
WHEN NEW.patient_id IS NOT (SELECT patient_id FROM pharmacy_residual_items WHERE item_key=NEW.item_key)
  OR NEW.patient_id IS NOT (SELECT patient_id FROM pharmacy_prescriptions WHERE prescription_id=NEW.prescription_id)
BEGIN SELECT RAISE(ABORT,'patient_mismatch'); END;
