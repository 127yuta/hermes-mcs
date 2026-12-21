-- Pending applications have no confirmed coverage yet. Keep them independent of the non-overlapping periods.
-- Each card is a snapshot. Replacing a period or withdrawing a file must not rewrite the earlier review.
CREATE TABLE pharmacy_care_reviews (
    review_id INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
    state TEXT NOT NULL CHECK (state IN ('applying','changing','verified','archive')),
    reviewed_on TEXT NOT NULL,
    coverage_id INTEGER REFERENCES pharmacy_patient_coverages(coverage_id),
    care_level TEXT NOT NULL DEFAULT '',
    started_on TEXT NOT NULL DEFAULT '',
    ended_on TEXT NOT NULL DEFAULT '',
    cert_valid_until TEXT NOT NULL DEFAULT '',
    certificate_id INTEGER REFERENCES patient_files(file_id),
    share_card_id INTEGER REFERENCES patient_files(file_id),
    share_percent INTEGER CHECK (share_percent BETWEEN 1 AND 100),
    actor_staff_id INTEGER NOT NULL REFERENCES staff(staff_id),
    at REAL NOT NULL,
    CHECK ((state IN ('verified','archive')) = (coverage_id IS NOT NULL)),
    CHECK (certificate_id IS NULL OR certificate_id IS NOT share_card_id)
);
CREATE INDEX pharmacy_care_reviews_patient ON pharmacy_care_reviews(patient_id,review_id);
CREATE TRIGGER pharmacy_care_reviews_patient BEFORE INSERT ON pharmacy_care_reviews
WHEN (NEW.coverage_id IS NOT NULL AND (SELECT patient_id FROM pharmacy_patient_coverages WHERE coverage_id=NEW.coverage_id AND kind='care') IS NOT NEW.patient_id)
  OR (NEW.certificate_id IS NOT NULL AND (SELECT patient_id FROM patient_files WHERE file_id=NEW.certificate_id AND kind='document' AND withdrawn_at IS NULL) IS NOT NEW.patient_id)
  OR (NEW.share_card_id IS NOT NULL AND (SELECT patient_id FROM patient_files WHERE file_id=NEW.share_card_id AND kind='document' AND withdrawn_at IS NULL) IS NOT NEW.patient_id)
BEGIN SELECT RAISE(ABORT, 'patient_mismatch'); END;
CREATE TRIGGER pharmacy_care_reviews_append_only_update BEFORE UPDATE ON pharmacy_care_reviews
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER pharmacy_care_reviews_append_only_delete BEFORE DELETE ON pharmacy_care_reviews
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
