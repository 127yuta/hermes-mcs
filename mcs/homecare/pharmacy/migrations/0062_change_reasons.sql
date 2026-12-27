-- Existing links deliberately have no version. Never fill them from the current prescription or source.
ALTER TABLE pharmacy_change_causes ADD COLUMN prescription_version INTEGER CHECK(prescription_version>0);
ALTER TABLE pharmacy_change_causes ADD COLUMN target_version INTEGER CHECK(target_version>0);
CREATE TRIGGER pharmacy_change_causes_versions_UPDATE BEFORE UPDATE OF prescription_version,target_version
  ON pharmacy_change_causes BEGIN SELECT RAISE(ABORT,'append_only'); END;
CREATE TABLE pharmacy_change_reasons (
  reason_id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  prescription_id INTEGER NOT NULL REFERENCES pharmacy_prescriptions(prescription_id),
  prescription_version INTEGER NOT NULL CHECK(prescription_version>0),
  position INTEGER NOT NULL CHECK(position>0),
  previous_id INTEGER REFERENCES pharmacy_prescriptions(prescription_id),
  previous_version INTEGER CHECK(previous_version>0),
  previous_position INTEGER CHECK(previous_position>0),
  change_kind TEXT NOT NULL CHECK(change_kind IN ('start','stop','increase','decrease','direction','switch','other')),
  reason_kind TEXT NOT NULL CHECK(reason_kind IN ('explicit','assessment','related','unknown')),
  cause_id INTEGER REFERENCES pharmacy_change_causes(cause_id),
  target_version INTEGER CHECK(target_version>0),
  source_field TEXT NOT NULL,
  source_quote TEXT NOT NULL CHECK(length(source_quote)<=1000),
  speaker TEXT NOT NULL CHECK(length(speaker)<=100),
  stated_on TEXT CHECK(stated_on IS NULL OR date(stated_on) IS stated_on),
  assessment TEXT NOT NULL CHECK(length(assessment)<=1000),
  confirmation TEXT NOT NULL CHECK(confirmation IN ('confirmed','pending')),
  snapshot_json TEXT NOT NULL CHECK(json_valid(snapshot_json)),
  fingerprint TEXT NOT NULL CHECK(length(fingerprint)=64),
  created_by INTEGER NOT NULL REFERENCES staff(staff_id),
  cancelled_at REAL,
  cancelled_by INTEGER REFERENCES staff(staff_id),
  withdrawal TEXT NOT NULL DEFAULT '' CHECK(length(withdrawal)<=200),
  version INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  CHECK((previous_id IS NULL)=(previous_version IS NULL) AND (previous_id IS NULL)=(previous_position IS NULL)),
  CHECK((change_kind IN ('start','stop'))=(previous_id IS NULL)),
  CHECK((cause_id IS NULL)=(target_version IS NULL)),
  CHECK(reason_kind NOT IN ('explicit','related') OR cause_id IS NOT NULL),
  CHECK((cancelled_at IS NULL)=(cancelled_by IS NULL)),
  CHECK(cancelled_at IS NULL OR length(trim(withdrawal))>0)
);
CREATE INDEX pharmacy_change_reasons_patient ON pharmacy_change_reasons(patient_id,prescription_id,prescription_version);
CREATE INDEX pharmacy_change_reasons_previous ON pharmacy_change_reasons(patient_id,previous_id,previous_version);
CREATE UNIQUE INDEX pharmacy_change_reasons_live ON pharmacy_change_reasons(patient_id,fingerprint) WHERE cancelled_at IS NULL;
CREATE TRIGGER pharmacy_change_reasons_patient_INSERT BEFORE INSERT ON pharmacy_change_reasons
WHEN NEW.patient_id IS NOT (SELECT patient_id FROM pharmacy_prescriptions WHERE prescription_id=NEW.prescription_id)
  OR (NEW.previous_id IS NOT NULL AND NEW.patient_id IS NOT (SELECT patient_id FROM pharmacy_prescriptions WHERE prescription_id=NEW.previous_id))
  OR (NEW.cause_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM pharmacy_change_causes c WHERE c.cause_id=NEW.cause_id
      AND c.patient_id=NEW.patient_id AND c.prescription_id=NEW.prescription_id AND c.cancelled_at IS NULL))
BEGIN SELECT RAISE(ABORT,'patient_mismatch'); END;
CREATE TRIGGER pharmacy_change_reasons_fixed_UPDATE BEFORE UPDATE OF patient_id,prescription_id,prescription_version,
  position,previous_id,previous_version,previous_position,change_kind,reason_kind,cause_id,target_version,source_field,
  source_quote,speaker,stated_on,assessment,confirmation,snapshot_json,fingerprint,created_by,created_at ON pharmacy_change_reasons
BEGIN SELECT RAISE(ABORT,'append_only'); END;
CREATE TRIGGER pharmacy_change_reasons_removed_UPDATE BEFORE UPDATE ON pharmacy_change_reasons
WHEN OLD.cancelled_at IS NOT NULL OR NEW.cancelled_at IS NULL OR NEW.version<>OLD.version+1
BEGIN SELECT RAISE(ABORT,'append_only'); END;
CREATE TRIGGER pharmacy_change_reasons_DELETE BEFORE DELETE ON pharmacy_change_reasons
BEGIN SELECT RAISE(ABORT,'append_only'); END;
CREATE INDEX pharmacy_dispensing_orders_patient_rx ON pharmacy_dispensing_orders(patient_id,prescription_id,order_id);
