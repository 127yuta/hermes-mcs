-- A completed dispensing is evidence only. Its owner, edition and key are those of 0076.
-- No historical prescription is interpreted as a dispensing during the upgrade.
CREATE TABLE pharmacy_dispensing_sources (
    read_source_id INTEGER PRIMARY KEY REFERENCES pharmacy_read_sources(read_source_id),
    patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
    dispensed_on TEXT NOT NULL CHECK (length(dispensed_on)=10 AND date(dispensed_on,'+0 days') IS dispensed_on),
    dispensing_no INTEGER NOT NULL CHECK (dispensing_no BETWEEN 1 AND 2000),
    source_position INTEGER NOT NULL CHECK (source_position BETWEEN 1 AND 2000),
    source_institution TEXT NOT NULL CHECK (length(trim(source_institution)) BETWEEN 1 AND 120),
    source_department TEXT CHECK (length(trim(source_department)) BETWEEN 1 AND 80),
    source_institution_code TEXT CHECK (length(source_institution_code)=10 AND
        source_institution_code NOT GLOB '*[^0-9]*' AND substr(source_institution_code,3,1) IN ('1','3')),
    state TEXT NOT NULL CHECK (state IN ('pending','linked','stale','voided')),
    version INTEGER NOT NULL CHECK (version>0),
    created_by INTEGER NOT NULL REFERENCES staff(staff_id),
    created_at REAL NOT NULL,
    updated_by INTEGER NOT NULL REFERENCES staff(staff_id),
    updated_at REAL NOT NULL,
    FOREIGN KEY(read_source_id,version) REFERENCES pharmacy_dispensing_source_versions(read_source_id,version)
        DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX pharmacy_dispensing_sources_history ON pharmacy_dispensing_sources(patient_id,state,dispensed_on);
CREATE INDEX pharmacy_dispensing_sources_active ON pharmacy_dispensing_sources(patient_id,dispensed_on,read_source_id)
    WHERE state!='voided';
CREATE TRIGGER pharmacy_dispensing_sources_owner BEFORE INSERT ON pharmacy_dispensing_sources
WHEN NEW.version!=1 OR EXISTS (SELECT 1 FROM pharmacy_dispensing_sources WHERE read_source_id=NEW.read_source_id)
  OR NOT EXISTS (
    SELECT 1 FROM pharmacy_read_sources s
    LEFT JOIN pharmacy_read_prescriptions b USING(read_source_id)
    LEFT JOIN pharmacy_prescriptions p USING(prescription_id)
    WHERE s.read_source_id=NEW.read_source_id AND s.patient_id=NEW.patient_id
      AND s.read_source_kind='techo' AND s.released_at IS NULL
      AND (b.prescription_id IS NULL OR p.dispensed_on=NEW.dispensed_on))
BEGIN SELECT RAISE(ABORT,'dispensing_source_mismatch'); END;
CREATE TRIGGER pharmacy_dispensing_sources_identity BEFORE UPDATE OF read_source_id,patient_id,dispensed_on,
    dispensing_no,source_position,source_institution,source_department,source_institution_code,created_by,created_at
    ON pharmacy_dispensing_sources
BEGIN SELECT RAISE(ABORT,'immutable_dispensing_source'); END;
CREATE TRIGGER pharmacy_dispensing_sources_current BEFORE UPDATE ON pharmacy_dispensing_sources
WHEN NEW.version!=OLD.version+1 OR (NEW.state!='voided' AND EXISTS (
    SELECT 1 FROM pharmacy_read_sources WHERE read_source_id=NEW.read_source_id AND released_at IS NOT NULL))
BEGIN SELECT RAISE(ABORT,'dispensing_source_version'); END;
CREATE TRIGGER pharmacy_dispensing_sources_no_delete BEFORE DELETE ON pharmacy_dispensing_sources
BEGIN SELECT RAISE(ABORT,'immutable_dispensing_source'); END;
CREATE TRIGGER pharmacy_dispensing_sources_held BEFORE UPDATE OF released_at ON pharmacy_read_sources
WHEN NEW.released_at IS NOT NULL AND EXISTS (
    SELECT 1 FROM pharmacy_dispensing_sources WHERE read_source_id=NEW.read_source_id AND state!='voided')
BEGIN SELECT RAISE(ABORT,'dispensing_source_active'); END;

-- Only the selected fields of the original section. In particular, no note or raw document column.
CREATE TABLE pharmacy_dispensing_source_lines (
    read_source_id INTEGER NOT NULL REFERENCES pharmacy_dispensing_sources(read_source_id),
    position INTEGER NOT NULL CHECK (position BETWEEN 1 AND 60),
    rp_no INTEGER NOT NULL CHECK (rp_no BETWEEN 1 AND 999),
    drug_name TEXT NOT NULL CHECK (length(trim(drug_name)) BETWEEN 1 AND 120),
    code_type TEXT NOT NULL CHECK (code_type IN ('none','receipt','mhlw','yj','hot')),
    drug_code TEXT CHECK (drug_code IS NULL OR (code_type!='none' AND length(drug_code) BETWEEN 1 AND 13
        AND drug_code NOT GLOB '*[^0-9A-Za-z.-]*')),
    generic_name TEXT CHECK (length(trim(generic_name)) BETWEEN 1 AND 120),
    strength TEXT CHECK (length(trim(strength)) BETWEEN 1 AND 120),
    form TEXT NOT NULL CHECK (form IN ('1','2','3','4','5','6','7','9','10')),
    amount TEXT NOT NULL CHECK (length(amount) BETWEEN 1 AND 12 AND amount NOT GLOB '*[^0-9.]*'
        AND amount NOT GLOB '*.*.*' AND (instr(amount,'.')=0 AND length(amount)<=6 OR
        instr(amount,'.') BETWEEN 2 AND 7 AND length(amount)-instr(amount,'.') BETWEEN 1 AND 5)),
    amount_basis TEXT NOT NULL CHECK (amount_basis IN ('daily','single','total','unknown')),
    unit TEXT NOT NULL CHECK (length(trim(unit)) BETWEEN 1 AND 12),
    potency INTEGER CHECK (potency IN (0,1)),
    usage TEXT CHECK (length(trim(usage)) BETWEEN 1 AND 100),
    usage_code_type TEXT NOT NULL CHECK (usage_code_type IN ('1','2')),
    usage_code TEXT CHECK (length(usage_code) BETWEEN 1 AND 16 AND usage_code NOT GLOB '*[^0-9A-Za-z.-]*'),
    quantity INTEGER NOT NULL CHECK (quantity BETWEEN 1 AND 999),
    quantity_unit TEXT NOT NULL CHECK (length(trim(quantity_unit)) BETWEEN 1 AND 100),
    unknown_reasons TEXT NOT NULL CHECK (json_valid(unknown_reasons) AND json_type(unknown_reasons)='array'),
    line_digest TEXT NOT NULL CHECK (length(line_digest)=64 AND line_digest NOT GLOB '*[^0-9a-f]*'),
    PRIMARY KEY(read_source_id,position),
    CHECK (usage IS NOT NULL OR form IN ('9','10')),
    CHECK ((usage_code_type='2')=(usage_code IS NOT NULL))
);
CREATE TRIGGER pharmacy_dispensing_source_lines_open BEFORE INSERT ON pharmacy_dispensing_source_lines
WHEN EXISTS (SELECT 1 FROM pharmacy_dispensing_source_versions WHERE read_source_id=NEW.read_source_id)
  OR NEW.position!=(SELECT coalesce(max(position),0)+1 FROM pharmacy_dispensing_source_lines
                     WHERE read_source_id=NEW.read_source_id)
  OR EXISTS (SELECT 1 FROM json_each(NEW.unknown_reasons) WHERE type!='text' OR value NOT IN
      ('drug','drug_name','drug_conflict','drug_candidate','material','usage','form','quantity','amount','amount_basis','comment'))
BEGIN SELECT RAISE(ABORT,'invalid_dispensing_line'); END;
CREATE TRIGGER pharmacy_dispensing_source_lines_no_update BEFORE UPDATE ON pharmacy_dispensing_source_lines
BEGIN SELECT RAISE(ABORT,'append_only'); END;
CREATE TRIGGER pharmacy_dispensing_source_lines_no_delete BEFORE DELETE ON pharmacy_dispensing_source_lines
BEGIN SELECT RAISE(ABORT,'append_only'); END;

-- Insert a version last, sealing its line set and its edges. Prescription positions below are historical:
-- never reference the mutable pharmacy_prescription_lines by FK or cascade their replacement.
CREATE TABLE pharmacy_dispensing_source_versions (
    read_source_id INTEGER NOT NULL REFERENCES pharmacy_dispensing_sources(read_source_id),
    version INTEGER NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('pending','linked','stale','voided')),
    prescription_id INTEGER REFERENCES pharmacy_prescriptions(prescription_id),
    prescription_version INTEGER CHECK (prescription_version>0),
    content_digest TEXT CHECK (length(content_digest)=64 AND content_digest NOT GLOB '*[^0-9a-f]*'),
    actor_staff_id INTEGER NOT NULL REFERENCES staff(staff_id),
    created_at REAL NOT NULL,
    PRIMARY KEY(read_source_id,version),
    CHECK ((state='linked')=(prescription_id IS NOT NULL) AND (state='linked')=(prescription_version IS NOT NULL)
        AND (state='linked')=(content_digest IS NOT NULL))
);
CREATE INDEX pharmacy_dispensing_source_versions_rx ON pharmacy_dispensing_source_versions(prescription_id,prescription_version);
CREATE TRIGGER pharmacy_dispensing_source_versions_no_update BEFORE UPDATE ON pharmacy_dispensing_source_versions
BEGIN SELECT RAISE(ABORT,'append_only'); END;
CREATE TRIGGER pharmacy_dispensing_source_versions_no_delete BEFORE DELETE ON pharmacy_dispensing_source_versions
BEGIN SELECT RAISE(ABORT,'append_only'); END;

CREATE TABLE pharmacy_dispensing_source_pairs (
    read_source_id INTEGER NOT NULL,
    version INTEGER NOT NULL,
    source_position INTEGER,
    prescription_position INTEGER CHECK (prescription_position BETWEEN 1 AND 60),
    prescription_line_digest TEXT CHECK (length(prescription_line_digest)=64
        AND prescription_line_digest NOT GLOB '*[^0-9a-f]*'),
    unmatched_reason TEXT CHECK (unmatched_reason IN
        ('unmatched','ambiguous','added','missing','incomparable','unlisted','partial')),
    FOREIGN KEY(read_source_id,version) REFERENCES pharmacy_dispensing_source_versions(read_source_id,version)
        DEFERRABLE INITIALLY DEFERRED,
    FOREIGN KEY(read_source_id,source_position) REFERENCES pharmacy_dispensing_source_lines(read_source_id,position),
    CHECK (source_position IS NOT NULL OR prescription_position IS NOT NULL),
    CHECK ((prescription_position IS NULL)=(prescription_line_digest IS NULL)),
    CHECK ((source_position IS NULL OR prescription_position IS NULL)=(unmatched_reason IS NOT NULL))
);
CREATE UNIQUE INDEX pharmacy_dispensing_source_pairs_edge ON pharmacy_dispensing_source_pairs
    (read_source_id,version,coalesce(source_position,0),coalesce(prescription_position,0));
CREATE TRIGGER pharmacy_dispensing_source_pairs_open BEFORE INSERT ON pharmacy_dispensing_source_pairs
WHEN NOT EXISTS (SELECT 1 FROM pharmacy_dispensing_sources WHERE read_source_id=NEW.read_source_id
                 AND version=NEW.version AND state='linked')
  OR EXISTS (SELECT 1 FROM pharmacy_dispensing_source_versions WHERE read_source_id=NEW.read_source_id AND version=NEW.version)
  OR EXISTS (SELECT 1 FROM pharmacy_dispensing_source_pairs WHERE read_source_id=NEW.read_source_id AND version=NEW.version
      AND (source_position=NEW.source_position OR prescription_position=NEW.prescription_position)
      AND (unmatched_reason IS NOT NULL OR NEW.unmatched_reason IS NOT NULL))
BEGIN SELECT RAISE(ABORT,'invalid_dispensing_pair'); END;
CREATE TRIGGER pharmacy_dispensing_source_pairs_no_update BEFORE UPDATE ON pharmacy_dispensing_source_pairs
BEGIN SELECT RAISE(ABORT,'append_only'); END;
CREATE TRIGGER pharmacy_dispensing_source_pairs_no_delete BEFORE DELETE ON pharmacy_dispensing_source_pairs
BEGIN SELECT RAISE(ABORT,'append_only'); END;

CREATE TRIGGER pharmacy_dispensing_source_versions_match BEFORE INSERT ON pharmacy_dispensing_source_versions
WHEN EXISTS (SELECT 1 FROM pharmacy_dispensing_source_versions WHERE read_source_id=NEW.read_source_id AND version=NEW.version)
  OR NOT EXISTS (
    SELECT 1 FROM pharmacy_dispensing_sources d
    WHERE d.read_source_id=NEW.read_source_id AND d.version=NEW.version AND d.state=NEW.state
      AND d.updated_by=NEW.actor_staff_id AND d.updated_at=NEW.created_at
      AND EXISTS (SELECT 1 FROM pharmacy_dispensing_source_lines WHERE read_source_id=d.read_source_id)
      AND (NEW.state!='linked' OR EXISTS (
        SELECT 1 FROM pharmacy_prescriptions p WHERE p.patient_id=d.patient_id AND p.prescription_id=NEW.prescription_id
          AND p.version=NEW.prescription_version AND p.voided_at IS NULL AND p.issued_on<=d.dispensed_on)))
  OR (NEW.state='linked' AND (
      NOT EXISTS (SELECT 1 FROM pharmacy_dispensing_source_pairs WHERE read_source_id=NEW.read_source_id AND version=NEW.version)
      OR EXISTS (SELECT 1 FROM pharmacy_dispensing_source_pairs e WHERE e.read_source_id=NEW.read_source_id
          AND e.version=NEW.version AND e.prescription_position IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM pharmacy_prescription_lines l WHERE l.prescription_id=NEW.prescription_id
              AND l.position=e.prescription_position))))
BEGIN SELECT RAISE(ABORT,'dispensing_version_mismatch'); END;
