-- 照会の開始、今回分の確認、その撤回を別々に残す。元の調整や照会は書き換えない。
CREATE TABLE pharmacy_zero_dispense_reviews (
  review_id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  issued_on TEXT NOT NULL CHECK (date(issued_on,'+0 days') IS issued_on),
  prescription_id INTEGER NOT NULL REFERENCES pharmacy_prescriptions(prescription_id),
  prescription_version INTEGER NOT NULL CHECK (prescription_version > 0),
  source_prescription_id INTEGER NOT NULL REFERENCES pharmacy_prescriptions(prescription_id),
  source_prescription_version INTEGER NOT NULL CHECK (source_prescription_version > 0),
  source_position INTEGER NOT NULL CHECK (source_position > 0),
  action TEXT NOT NULL CHECK (action IN ('inquire','confirm','withdraw')),
  reason TEXT NOT NULL CHECK (length(reason)<=200 AND (action='inquire' OR length(trim(reason))>0)),
  inquiry_id INTEGER REFERENCES pharmacy_inquiries(inquiry_id),
  inquiry_version INTEGER CHECK (inquiry_version > 0),
  revision TEXT NOT NULL UNIQUE CHECK (length(revision)=64),
  basis_json TEXT NOT NULL CHECK (json_valid(basis_json) AND json_type(basis_json)='object'),
  created_by INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL,
  CHECK ((inquiry_id IS NULL)=(inquiry_version IS NULL)),
  CHECK (action!='inquire' OR inquiry_id IS NOT NULL)
);
CREATE INDEX pharmacy_zero_dispense_reviews_group ON pharmacy_zero_dispense_reviews(
  patient_id,issued_on,source_prescription_id,source_prescription_version,source_position,review_id
);
CREATE INDEX pharmacy_zero_dispense_reviews_inquiry ON pharmacy_zero_dispense_reviews(inquiry_id)
  WHERE inquiry_id IS NOT NULL;
CREATE TRIGGER pharmacy_zero_dispense_reviews_patient BEFORE INSERT ON pharmacy_zero_dispense_reviews
WHEN NEW.patient_id IS NOT (SELECT patient_id FROM pharmacy_prescriptions WHERE prescription_id=NEW.prescription_id)
  OR NEW.patient_id IS NOT (SELECT patient_id FROM pharmacy_prescriptions WHERE prescription_id=NEW.source_prescription_id)
  OR (NEW.inquiry_id IS NOT NULL AND NEW.patient_id IS NOT
      (SELECT patient_id FROM pharmacy_inquiries WHERE inquiry_id=NEW.inquiry_id))
BEGIN SELECT RAISE(ABORT,'patient_mismatch'); END;
CREATE TRIGGER pharmacy_zero_dispense_reviews_append_only_update BEFORE UPDATE ON pharmacy_zero_dispense_reviews
BEGIN SELECT RAISE(ABORT,'append_only'); END;
CREATE TRIGGER pharmacy_zero_dispense_reviews_append_only_delete BEFORE DELETE ON pharmacy_zero_dispense_reviews
BEGIN SELECT RAISE(ABORT,'append_only'); END;
