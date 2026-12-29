-- Keep the 0047 key and its partial unique index. A missing source or edition on an older
-- prescription stays unknown. Reverting requires a backup from before this migration.
ALTER TABLE pharmacy_prescriptions ADD COLUMN read_source_kind TEXT
    CHECK (read_source_kind IS NULL OR (entry_method='read' AND read_key IS NOT NULL AND (
        (read_source_kind='techo' AND dispensed_on IS NOT NULL) OR
        (read_source_kind='rx' AND dispensed_on IS NULL))));
ALTER TABLE pharmacy_prescriptions ADD COLUMN read_source_version TEXT
    CHECK ((read_source_kind IS NULL) = (read_source_version IS NULL) AND (
        read_source_version IS NULL OR
        (read_source_kind='techo' AND read_source_version IN ('02','03','04','05','06','07','08')) OR
        (read_source_kind='rx' AND read_source_version='11')));
ALTER TABLE pharmacy_prescriptions ADD COLUMN issued_on_basis TEXT
    CHECK (issued_on_basis IS NULL OR issued_on_basis IN ('manual','corrected') OR
           (issued_on_basis='same_as_dispensed' AND read_source_kind IS 'techo' AND issued_on=dispensed_on) OR
           (issued_on_basis='rx_51' AND read_source_kind IS 'rx'));
ALTER TABLE pharmacy_prescriptions ADD COLUMN read_key_version INTEGER
    CHECK (read_key_version IS NULL OR (read_key_version=2 AND read_source_kind IS 'rx'));
ALTER TABLE pharmacy_prescriptions ADD COLUMN legacy_read_key TEXT
    CHECK ((read_key_version IS NULL) = (legacy_read_key IS NULL) AND
           (legacy_read_key IS NULL OR (typeof(legacy_read_key)='text' AND length(legacy_read_key)=64
                                        AND legacy_read_key NOT GLOB '*[^0-9a-f]*')));

-- One source can be held by both the originating prescription and its dispensing document.
-- Re-registering a released key creates another source. Old owners keep their own identity.
CREATE TABLE pharmacy_read_sources (
    read_source_id INTEGER PRIMARY KEY,
    patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
    read_source_kind TEXT,
    read_source_version TEXT,
    read_key TEXT NOT NULL CHECK (typeof(read_key)='text' AND length(read_key)=64 AND read_key NOT GLOB '*[^0-9a-f]*'),
    read_key_version INTEGER CHECK (read_key_version IS NULL OR (read_key_version=2 AND read_source_kind IS 'rx')),
    legacy_read_key TEXT CHECK (legacy_read_key IS NULL OR (typeof(legacy_read_key)='text' AND length(legacy_read_key)=64
                                                          AND legacy_read_key NOT GLOB '*[^0-9a-f]*')),
    released_at REAL,
    version INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    CHECK ((read_key_version IS NULL) = (legacy_read_key IS NULL)),
    CHECK ((read_source_kind IS NULL) = (read_source_version IS NULL) AND (
        read_source_kind IS NULL OR
        (read_source_kind='techo' AND read_source_version IN ('02','03','04','05','06','07','08')) OR
        (read_source_kind='rx' AND read_source_version='11')))
);
CREATE UNIQUE INDEX pharmacy_read_sources_active ON pharmacy_read_sources(read_key) WHERE released_at IS NULL;
CREATE INDEX pharmacy_read_sources_history ON pharmacy_read_sources(read_key,patient_id);
CREATE INDEX pharmacy_read_sources_legacy ON pharmacy_read_sources(legacy_read_key) WHERE legacy_read_key IS NOT NULL;
CREATE TRIGGER pharmacy_read_sources_identity BEFORE UPDATE OF read_source_id,patient_id,read_source_kind,
    read_source_version,read_key,read_key_version,legacy_read_key ON pharmacy_read_sources
BEGIN SELECT RAISE(ABORT,'immutable_read_source'); END;

-- The original binding never moves, including after a void. Subsequent reconciliations
-- are independent of the origin of a prescription.
CREATE TABLE pharmacy_read_prescriptions (
    prescription_id INTEGER PRIMARY KEY REFERENCES pharmacy_prescriptions(prescription_id),
    read_source_id INTEGER NOT NULL UNIQUE REFERENCES pharmacy_read_sources(read_source_id)
);
CREATE TRIGGER pharmacy_read_prescriptions_match BEFORE INSERT ON pharmacy_read_prescriptions
WHEN NOT EXISTS (
    SELECT 1 FROM pharmacy_prescriptions p JOIN pharmacy_read_sources s USING(patient_id)
    WHERE p.prescription_id=NEW.prescription_id AND s.read_source_id=NEW.read_source_id
      AND p.read_key=s.read_key AND p.read_key_version IS s.read_key_version AND p.legacy_read_key IS s.legacy_read_key
      AND p.read_source_kind IS s.read_source_kind AND p.read_source_version IS s.read_source_version
      AND (p.voided_at IS NOT NULL OR s.released_at IS NULL))
BEGIN SELECT RAISE(ABORT,'read_source_mismatch'); END;
CREATE TRIGGER pharmacy_read_prescriptions_no_update BEFORE UPDATE ON pharmacy_read_prescriptions
BEGIN SELECT RAISE(ABORT,'append_only'); END;
CREATE TRIGGER pharmacy_read_prescriptions_no_delete BEFORE DELETE ON pharmacy_read_prescriptions
BEGIN SELECT RAISE(ABORT,'append_only'); END;
CREATE TRIGGER pharmacy_prescriptions_read_identity BEFORE UPDATE OF patient_id,read_key,read_key_version,
    legacy_read_key,read_source_kind,read_source_version,dispensed_on ON pharmacy_prescriptions
WHEN OLD.read_key IS NOT NULL AND (NEW.patient_id IS NOT OLD.patient_id OR NEW.read_key IS NOT OLD.read_key
    OR NEW.read_key_version IS NOT OLD.read_key_version OR NEW.legacy_read_key IS NOT OLD.legacy_read_key
    OR NEW.read_source_kind IS NOT OLD.read_source_kind OR NEW.read_source_version IS NOT OLD.read_source_version
    OR NEW.dispensed_on IS NOT OLD.dispensed_on)
BEGIN SELECT RAISE(ABORT,'immutable_read_source'); END;

-- The two ids coincide only during this initial copy. No key is derived from the current lines.
INSERT INTO pharmacy_read_sources(read_source_id,patient_id,read_key,released_at,created_at,updated_at)
SELECT prescription_id,patient_id,read_key,voided_at,created_at,updated_at
FROM pharmacy_prescriptions WHERE read_key IS NOT NULL;
INSERT INTO pharmacy_read_prescriptions(prescription_id,read_source_id)
SELECT prescription_id,prescription_id FROM pharmacy_prescriptions WHERE read_key IS NOT NULL;

-- Fail the entire migration transaction if any source or original binding is missing or extra.
CREATE TEMP TABLE pharmacy_read_source_copy_check (valid INTEGER NOT NULL CHECK(valid=1));
INSERT INTO pharmacy_read_source_copy_check
SELECT count(*)=(SELECT count(*) FROM pharmacy_read_sources)
   AND count(*)=(SELECT count(*) FROM pharmacy_read_prescriptions)
   AND count(*)=count(s.read_source_id)
FROM pharmacy_prescriptions p
LEFT JOIN pharmacy_read_prescriptions b USING(prescription_id)
LEFT JOIN pharmacy_read_sources s ON s.read_source_id=b.read_source_id AND s.patient_id=p.patient_id
    AND s.read_key=p.read_key AND s.released_at IS p.voided_at
WHERE p.read_key IS NOT NULL;
DROP TABLE pharmacy_read_source_copy_check;
