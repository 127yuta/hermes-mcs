CREATE TABLE pharmacy_prep_reasons (
    prescription_id INTEGER NOT NULL REFERENCES pharmacy_prescriptions(prescription_id),
    version INTEGER NOT NULL CHECK (version >= 1),
    reason TEXT NOT NULL CHECK (length(reason) <= 200),
    PRIMARY KEY (prescription_id, version)
);
CREATE TRIGGER pharmacy_prep_reasons_append_only_update BEFORE UPDATE ON pharmacy_prep_reasons
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER pharmacy_prep_reasons_append_only_delete BEFORE DELETE ON pharmacy_prep_reasons
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
