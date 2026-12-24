CREATE TABLE pharmacy_inquiries (
  inquiry_id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  kind TEXT NOT NULL CHECK(kind IN ('proposal','inquiry')),
  category TEXT NOT NULL CHECK(category IN ('residual','duplicate','interaction','form','support','other')),
  visit_id INTEGER REFERENCES visits(visit_id),
  prescription_id INTEGER REFERENCES pharmacy_prescriptions(prescription_id),
  residual_item_key INTEGER,
  target_drug TEXT NOT NULL DEFAULT '' CHECK(length(target_drug)<=100),
  content TEXT NOT NULL CHECK(length(trim(content)) BETWEEN 1 AND 1000),
  rationale TEXT NOT NULL DEFAULT '' CHECK(length(rationale)<=1000),
  to_whom TEXT NOT NULL DEFAULT '' CHECK(length(to_whom)<=100),
  channel TEXT NOT NULL DEFAULT '' CHECK(channel IN ('','phone','fax','visit','ict')),
  status TEXT NOT NULL DEFAULT 'draft' CHECK(status IN ('draft','sent','reflected','partial','rejected','withdrawn')),
  sent_at TEXT, sent_by INTEGER REFERENCES staff(staff_id),
  answered_at TEXT, answer TEXT NOT NULL DEFAULT '' CHECK(length(answer)<=1000),
  answer_source TEXT NOT NULL DEFAULT '' CHECK(length(answer_source)<=200),
  reflected_prescription_id INTEGER REFERENCES pharmacy_prescriptions(prescription_id),
  reflected_scope TEXT NOT NULL DEFAULT '' CHECK(length(reflected_scope)<=500),
  reason TEXT NOT NULL DEFAULT '' CHECK(length(reason)<=200),
  version INTEGER NOT NULL DEFAULT 1, created_by INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL, updated_at REAL NOT NULL,
  CHECK ((sent_at IS NULL) = (sent_by IS NULL)),
  CHECK (status IN ('draft','withdrawn') OR sent_at IS NOT NULL),
  CHECK (answered_at IS NULL OR (sent_at IS NOT NULL AND answered_at>=sent_at AND answer<>'')),
  CHECK (status NOT IN ('reflected','partial','rejected') OR answered_at IS NOT NULL),
  CHECK ((status IN ('reflected','partial')) = (reflected_prescription_id IS NOT NULL)),
  CHECK (status<>'partial' OR reflected_scope<>''),
  CHECK (status<>'withdrawn' OR reason<>'')
);
CREATE INDEX pharmacy_inquiries_patient ON pharmacy_inquiries(patient_id,inquiry_id);
CREATE INDEX pharmacy_inquiries_timeline ON pharmacy_inquiries(patient_id,sent_at,inquiry_id);
CREATE INDEX pharmacy_inquiries_target ON pharmacy_inquiries(prescription_id);
CREATE INDEX pharmacy_inquiries_reflected ON pharmacy_inquiries(reflected_prescription_id);
CREATE TRIGGER pharmacy_inquiries_patient_INSERT BEFORE INSERT ON pharmacy_inquiries
WHEN (NEW.visit_id IS NOT NULL AND NEW.patient_id IS NOT (SELECT patient_id FROM visits WHERE visit_id=NEW.visit_id))
  OR (NEW.prescription_id IS NOT NULL AND NEW.patient_id IS NOT (SELECT patient_id FROM pharmacy_prescriptions WHERE prescription_id=NEW.prescription_id))
  OR (NEW.reflected_prescription_id IS NOT NULL AND NEW.patient_id IS NOT (SELECT patient_id FROM pharmacy_prescriptions WHERE prescription_id=NEW.reflected_prescription_id))
BEGIN SELECT RAISE(ABORT,'patient_mismatch'); END;
CREATE TRIGGER pharmacy_inquiries_patient_UPDATE BEFORE UPDATE ON pharmacy_inquiries
WHEN (NEW.visit_id IS NOT NULL AND NEW.patient_id IS NOT (SELECT patient_id FROM visits WHERE visit_id=NEW.visit_id))
  OR (NEW.prescription_id IS NOT NULL AND NEW.patient_id IS NOT (SELECT patient_id FROM pharmacy_prescriptions WHERE prescription_id=NEW.prescription_id))
  OR (NEW.reflected_prescription_id IS NOT NULL AND NEW.patient_id IS NOT (SELECT patient_id FROM pharmacy_prescriptions WHERE prescription_id=NEW.reflected_prescription_id))
BEGIN SELECT RAISE(ABORT,'patient_mismatch'); END;
