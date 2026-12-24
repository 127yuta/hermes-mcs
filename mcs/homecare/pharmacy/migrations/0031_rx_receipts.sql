CREATE TABLE pharmacy_rx_receipts (
  receipt_id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  received_at TEXT NOT NULL CHECK (length(received_at)=16 AND strftime('%Y-%m-%dT%H:%M',received_at) IS received_at AND substr(received_at,12,2)<'24'),
  channel TEXT NOT NULL CHECK (channel IN ('fax','original','visit_physician','visit_family','office','other')),
  visit_id INTEGER REFERENCES visits(visit_id),
  received_by INTEGER NOT NULL REFERENCES staff(staff_id),
  institution TEXT NOT NULL DEFAULT '' CHECK(length(institution)<=100),
  prescriber TEXT NOT NULL DEFAULT '' CHECK(length(prescriber)<=60),
  issued_on TEXT CHECK(issued_on IS NULL OR date(issued_on) IS issued_on),
  file_id INTEGER REFERENCES patient_files(file_id),
  prescription_id INTEGER REFERENCES pharmacy_prescriptions(prescription_id),
  reception_source INTEGER NOT NULL DEFAULT 0 CHECK(reception_source IN (0,1)),
  note TEXT NOT NULL DEFAULT '' CHECK(length(note)<=200),
  residual_instruction TEXT NOT NULL DEFAULT '',
  cancelled_at REAL, cancelled_by INTEGER REFERENCES staff(staff_id),
  version INTEGER NOT NULL DEFAULT 1, created_by INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL, updated_at REAL NOT NULL,
  CHECK (reception_source=0 OR (prescription_id IS NOT NULL AND cancelled_at IS NULL)),
  CHECK ((cancelled_at IS NULL) = (cancelled_by IS NULL)),
  CHECK ((channel IN ('visit_physician','visit_family')) = (visit_id IS NOT NULL))
);
CREATE UNIQUE INDEX pharmacy_rx_receipts_source ON pharmacy_rx_receipts(prescription_id) WHERE reception_source=1;
CREATE INDEX pharmacy_rx_receipts_patient ON pharmacy_rx_receipts(patient_id,received_at,receipt_id);
CREATE INDEX pharmacy_rx_receipts_pending ON pharmacy_rx_receipts(received_at,receipt_id)
  WHERE prescription_id IS NULL AND cancelled_at IS NULL;
CREATE INDEX pharmacy_rx_receipts_prescription ON pharmacy_rx_receipts(prescription_id);
CREATE TRIGGER pharmacy_rx_receipts_patient_INSERT BEFORE INSERT ON pharmacy_rx_receipts
WHEN (NEW.visit_id IS NOT NULL AND NEW.patient_id IS NOT (SELECT patient_id FROM visits WHERE visit_id=NEW.visit_id))
  OR (NEW.file_id IS NOT NULL AND NEW.patient_id IS NOT (SELECT patient_id FROM patient_files WHERE file_id=NEW.file_id))
  OR (NEW.prescription_id IS NOT NULL AND NEW.patient_id IS NOT (SELECT patient_id FROM pharmacy_prescriptions WHERE prescription_id=NEW.prescription_id))
BEGIN SELECT RAISE(ABORT,'patient_mismatch'); END;
CREATE TRIGGER pharmacy_rx_receipts_patient_UPDATE BEFORE UPDATE ON pharmacy_rx_receipts
WHEN (NEW.visit_id IS NOT NULL AND NEW.patient_id IS NOT (SELECT patient_id FROM visits WHERE visit_id=NEW.visit_id))
  OR (NEW.file_id IS NOT NULL AND NEW.patient_id IS NOT (SELECT patient_id FROM patient_files WHERE file_id=NEW.file_id))
  OR (NEW.prescription_id IS NOT NULL AND NEW.patient_id IS NOT (SELECT patient_id FROM pharmacy_prescriptions WHERE prescription_id=NEW.prescription_id))
BEGIN SELECT RAISE(ABORT,'patient_mismatch'); END;
