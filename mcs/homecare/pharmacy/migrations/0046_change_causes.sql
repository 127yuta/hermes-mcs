-- What a pharmacist chose as the cause of a change on the drug timeline (#1425): a visit or an inquiry
-- joined to the prescription where the change shows. Nearness alone joins nothing; a person picks each one.
-- The prescription's lines, version and digests stay as they were: the join lives on this side only.
-- A visit's own cause (visits.cause) answers "why the visit took place" and is a different relation.
-- A row is never edited in place or deleted: removing a join marks the row, as with the drug links.
-- One way: a ledger with this migration is refused by the code before it; going back means restoring a backup.
CREATE TABLE pharmacy_change_causes (
  cause_id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  prescription_id INTEGER NOT NULL REFERENCES pharmacy_prescriptions(prescription_id),
  visit_id INTEGER REFERENCES visits(visit_id),
  inquiry_id INTEGER REFERENCES pharmacy_inquiries(inquiry_id),
  created_by INTEGER NOT NULL REFERENCES staff(staff_id),
  cancelled_at REAL,
  cancelled_by INTEGER REFERENCES staff(staff_id),
  version INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  CHECK ((visit_id IS NULL) <> (inquiry_id IS NULL)),
  CHECK ((cancelled_at IS NULL) = (cancelled_by IS NULL))
);
CREATE INDEX pharmacy_change_causes_patient ON pharmacy_change_causes(patient_id, prescription_id);
-- One live join per prescription and target: the writer checks first, this keeps a race from storing it twice.
CREATE UNIQUE INDEX pharmacy_change_causes_live ON pharmacy_change_causes(
  prescription_id, COALESCE(visit_id, 0), COALESCE(inquiry_id, 0)) WHERE cancelled_at IS NULL;
CREATE TRIGGER pharmacy_change_causes_patient_INSERT BEFORE INSERT ON pharmacy_change_causes
WHEN NEW.patient_id IS NOT (SELECT patient_id FROM pharmacy_prescriptions WHERE prescription_id=NEW.prescription_id)
  OR (NEW.visit_id IS NOT NULL AND NEW.patient_id IS NOT (SELECT patient_id FROM visits WHERE visit_id=NEW.visit_id))
  OR (NEW.inquiry_id IS NOT NULL AND NEW.patient_id IS NOT (SELECT patient_id FROM pharmacy_inquiries WHERE inquiry_id=NEW.inquiry_id))
BEGIN SELECT RAISE(ABORT,'patient_mismatch'); END;
-- What a row joins never changes; only its removal (cancelled_*, version, updated_at) is written later.
CREATE TRIGGER pharmacy_change_causes_targets_UPDATE BEFORE UPDATE OF patient_id, prescription_id, visit_id, inquiry_id,
  created_by, created_at ON pharmacy_change_causes
BEGIN SELECT RAISE(ABORT,'append_only'); END;
