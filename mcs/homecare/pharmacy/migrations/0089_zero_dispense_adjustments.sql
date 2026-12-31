CREATE TABLE pharmacy_zero_dispense_adjustments (
  adjustment_id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  category TEXT NOT NULL DEFAULT 'residual' CHECK (category='residual'),
  prescription_id INTEGER NOT NULL REFERENCES pharmacy_prescriptions(prescription_id),
  prescription_version INTEGER NOT NULL CHECK (prescription_version > 0),
  source_prescription_id INTEGER NOT NULL REFERENCES pharmacy_prescriptions(prescription_id),
  source_prescription_version INTEGER NOT NULL CHECK (source_prescription_version > 0),
  source_position INTEGER NOT NULL CHECK (source_position > 0),
  source_digest TEXT NOT NULL CHECK (length(source_digest)=64 AND source_digest NOT GLOB '*[^0-9a-f]*'),
  outcome TEXT NOT NULL CHECK (outcome IN ('not_dispensed', 'removed')),
  scope TEXT NOT NULL CHECK (scope='linked'),
  role TEXT NOT NULL CHECK (role IN ('continue', 'temporary', 'bridge', 'not_continue')),
  reason TEXT NOT NULL CHECK (length(trim(reason)) BETWEEN 1 AND 200),
  inquiry_id INTEGER REFERENCES pharmacy_inquiries(inquiry_id),
  inquiry_version INTEGER CHECK (inquiry_version IS NULL OR inquiry_version > 0),
  inquiry_reflected_version INTEGER CHECK (inquiry_reflected_version IS NULL OR inquiry_reflected_version > 0),
  inquiry_scope TEXT NOT NULL DEFAULT '' CHECK (length(inquiry_scope)<=500),
  cancel_reason TEXT NOT NULL DEFAULT '' CHECK (length(cancel_reason)<=200),
  cancelled_at REAL,
  cancelled_by INTEGER REFERENCES staff(staff_id),
  version INTEGER NOT NULL DEFAULT 1,
  created_by INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  CHECK ((cancelled_at IS NULL) = (cancelled_by IS NULL)),
  CHECK ((inquiry_id IS NULL) = (inquiry_version IS NULL)),
  CHECK ((inquiry_id IS NULL) = (inquiry_reflected_version IS NULL))
);

CREATE UNIQUE INDEX pharmacy_zero_dispense_adjustments_active
  ON pharmacy_zero_dispense_adjustments(
    patient_id, prescription_id, source_prescription_id, source_prescription_version, source_position
  ) WHERE cancelled_at IS NULL;

CREATE INDEX pharmacy_zero_dispense_adjustments_patient
  ON pharmacy_zero_dispense_adjustments(patient_id, adjustment_id);
CREATE INDEX pharmacy_zero_dispense_adjustments_open
  ON pharmacy_zero_dispense_adjustments(patient_id, source_prescription_id, source_position)
  WHERE cancelled_at IS NULL;
CREATE INDEX pharmacy_zero_dispense_adjustments_prescription
  ON pharmacy_zero_dispense_adjustments(prescription_id);
CREATE INDEX pharmacy_zero_dispense_adjustments_inquiry
  ON pharmacy_zero_dispense_adjustments(inquiry_id) WHERE inquiry_id IS NOT NULL;

CREATE TRIGGER pharmacy_zero_dispense_adjustments_target_patient
AFTER INSERT ON pharmacy_zero_dispense_adjustments
WHEN (SELECT patient_id FROM pharmacy_prescriptions WHERE prescription_id=NEW.prescription_id)<>NEW.patient_id
BEGIN
  SELECT RAISE(ABORT, 'pharmacy_zero_dispense_adjustments patient mismatch');
END;
CREATE TRIGGER pharmacy_zero_dispense_adjustments_target_patient_update
AFTER UPDATE OF patient_id, prescription_id ON pharmacy_zero_dispense_adjustments
WHEN (SELECT patient_id FROM pharmacy_prescriptions WHERE prescription_id=NEW.prescription_id)<>NEW.patient_id
BEGIN
  SELECT RAISE(ABORT, 'pharmacy_zero_dispense_adjustments patient mismatch');
END;

CREATE TRIGGER pharmacy_zero_dispense_adjustments_source_patient
AFTER INSERT ON pharmacy_zero_dispense_adjustments
WHEN (SELECT patient_id FROM pharmacy_prescriptions WHERE prescription_id=NEW.source_prescription_id)<>NEW.patient_id
BEGIN
  SELECT RAISE(ABORT, 'pharmacy_zero_dispense_adjustments patient mismatch');
END;
CREATE TRIGGER pharmacy_zero_dispense_adjustments_source_patient_update
AFTER UPDATE OF patient_id, source_prescription_id ON pharmacy_zero_dispense_adjustments
WHEN (SELECT patient_id FROM pharmacy_prescriptions WHERE prescription_id=NEW.source_prescription_id)<>NEW.patient_id
BEGIN
  SELECT RAISE(ABORT, 'pharmacy_zero_dispense_adjustments patient mismatch');
END;

CREATE TRIGGER pharmacy_zero_dispense_adjustments_inquiry_patient
AFTER INSERT ON pharmacy_zero_dispense_adjustments
WHEN NEW.inquiry_id IS NOT NULL
 AND (SELECT patient_id FROM pharmacy_inquiries WHERE inquiry_id=NEW.inquiry_id)<>NEW.patient_id
BEGIN
  SELECT RAISE(ABORT, 'pharmacy_zero_dispense_adjustments patient mismatch');
END;
CREATE TRIGGER pharmacy_zero_dispense_adjustments_inquiry_patient_update
AFTER UPDATE OF patient_id, inquiry_id ON pharmacy_zero_dispense_adjustments
WHEN NEW.inquiry_id IS NOT NULL
 AND (SELECT patient_id FROM pharmacy_inquiries WHERE inquiry_id=NEW.inquiry_id)<>NEW.patient_id
BEGIN
  SELECT RAISE(ABORT, 'pharmacy_zero_dispense_adjustments patient mismatch');
END;
