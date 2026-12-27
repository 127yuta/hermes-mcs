-- A transition and each of its medicines have independent, append-only revisions.
-- A NULL transition_id denotes the transition itself. Child rows pin the precise header they reviewed.
CREATE TABLE pharmacy_discharge_entries (
    entry_id INTEGER PRIMARY KEY,
    patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
    original_id INTEGER REFERENCES pharmacy_discharge_entries(entry_id),
    previous_id INTEGER UNIQUE REFERENCES pharmacy_discharge_entries(entry_id),
    version INTEGER NOT NULL CHECK(version >= 1),
    transition_id INTEGER REFERENCES pharmacy_discharge_entries(entry_id),
    transition_version INTEGER,
    state TEXT NOT NULL CHECK(state IN ('schedule','unchecked','different','inquiring','confirmed','excluded')),
    owner_id INTEGER REFERENCES staff(staff_id),
    due_on TEXT,
    prescription_id INTEGER REFERENCES pharmacy_prescriptions(prescription_id),
    prescription_version INTEGER,
    position INTEGER,
    inquiry_id INTEGER REFERENCES pharmacy_inquiries(inquiry_id),
    inquiry_version INTEGER,
    details TEXT NOT NULL CHECK(json_valid(details)),
    actor_staff_id INTEGER NOT NULL REFERENCES staff(staff_id),
    created_at REAL NOT NULL,
    CHECK ((original_id IS NULL)=(previous_id IS NULL) AND (previous_id IS NULL)=(version=1)),
    CHECK ((transition_id IS NULL)=(state='schedule') AND (transition_id IS NULL)=(transition_version IS NULL)),
    CHECK ((prescription_id IS NULL)=(prescription_version IS NULL) AND (prescription_id IS NULL)=(position IS NULL)),
    CHECK ((inquiry_id IS NULL)=(inquiry_version IS NULL))
);
CREATE INDEX pharmacy_discharge_entries_patient ON pharmacy_discharge_entries(patient_id,transition_id);
CREATE UNIQUE INDEX pharmacy_discharge_entries_version ON pharmacy_discharge_entries(original_id,version);
CREATE TRIGGER pharmacy_discharge_entries_links BEFORE INSERT ON pharmacy_discharge_entries
WHEN (NEW.transition_id IS NOT NULL AND NOT EXISTS (
    SELECT 1 FROM pharmacy_discharge_entries WHERE entry_id=NEW.transition_id AND patient_id=NEW.patient_id
    AND transition_id IS NULL AND original_id IS NULL))
 OR (NEW.previous_id IS NOT NULL AND NOT EXISTS (
    SELECT 1 FROM pharmacy_discharge_entries WHERE entry_id=NEW.previous_id AND patient_id=NEW.patient_id
    AND transition_id IS NEW.transition_id AND coalesce(original_id,entry_id)=NEW.original_id AND version=NEW.version-1))
 OR (NEW.prescription_id IS NOT NULL AND NEW.patient_id IS NOT
     (SELECT patient_id FROM pharmacy_prescriptions WHERE prescription_id=NEW.prescription_id))
 OR (NEW.inquiry_id IS NOT NULL AND NEW.patient_id IS NOT
     (SELECT patient_id FROM pharmacy_inquiries WHERE inquiry_id=NEW.inquiry_id))
BEGIN SELECT RAISE(ABORT, 'patient_mismatch'); END;
CREATE TRIGGER pharmacy_discharge_entries_append_only_update BEFORE UPDATE ON pharmacy_discharge_entries
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER pharmacy_discharge_entries_append_only_delete BEFORE DELETE ON pharmacy_discharge_entries
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
