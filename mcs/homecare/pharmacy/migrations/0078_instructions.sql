-- Only records with additional instructions pay for a lookup. Receipt, confirmation,
-- void and restore can advance the prescription version without rewriting its instructions.
ALTER TABLE pharmacy_prescriptions ADD COLUMN instruction_version INTEGER
    CHECK (instruction_version IS NULL OR instruction_version BETWEEN 1 AND version);

-- Seal each set by inserting its version last. Historical targets deliberately
-- reference the versioned positions, not mutable prescription lines.
CREATE TABLE pharmacy_instruction_versions (
    owner_kind TEXT NOT NULL CHECK (owner_kind IN ('prescription','dispensing')),
    owner_id INTEGER NOT NULL CHECK (owner_id>0),
    version INTEGER NOT NULL CHECK (version>0),
    patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
    instruction_count INTEGER NOT NULL CHECK (instruction_count BETWEEN 0 AND 240),
    actor_staff_id INTEGER NOT NULL REFERENCES staff(staff_id),
    created_at REAL NOT NULL,
    PRIMARY KEY (owner_kind,owner_id,version)
);
CREATE TRIGGER pharmacy_instruction_versions_no_update BEFORE UPDATE ON pharmacy_instruction_versions
BEGIN SELECT RAISE(ABORT,'append_only'); END;
CREATE TRIGGER pharmacy_instruction_versions_no_delete BEFORE DELETE ON pharmacy_instruction_versions
BEGIN SELECT RAISE(ABORT,'append_only'); END;

CREATE TABLE pharmacy_instructions (
    owner_kind TEXT NOT NULL,
    owner_id INTEGER NOT NULL,
    version INTEGER NOT NULL,
    ordinal INTEGER NOT NULL CHECK (ordinal BETWEEN 1 AND 240),
    kind TEXT NOT NULL CHECK (length(kind) BETWEEN 1 AND 40 AND kind NOT GLOB '*[^a-z_]*'),
    status TEXT NOT NULL CHECK (status IN ('unknown','not_applicable','omitted','none','conflict','confirmed')),
    origin TEXT NOT NULL CHECK (origin IN ('manual','corrected','read','prescription','dispensing')),
    source_id INTEGER CHECK (source_id>0),
    source_version INTEGER CHECK (source_version>0),
    starts_on TEXT CHECK (length(starts_on)=10 AND date(starts_on,'+0 days') IS starts_on),
    ends_on TEXT CHECK (length(ends_on)=10 AND date(ends_on,'+0 days') IS ends_on),
    timings TEXT NOT NULL CHECK (json_valid(timings) AND json_type(timings)='array'),
    details TEXT NOT NULL CHECK (json_valid(details) AND json_type(details)='object'),
    PRIMARY KEY (owner_kind,owner_id,version,ordinal),
    FOREIGN KEY (owner_kind,owner_id,version) REFERENCES pharmacy_instruction_versions(owner_kind,owner_id,version)
        DEFERRABLE INITIALLY DEFERRED,
    CHECK ((origin IN ('prescription','dispensing'))=(source_id IS NOT NULL)
       AND (source_id IS NULL)=(source_version IS NULL)),
    CHECK (ends_on>=starts_on)
);
CREATE TRIGGER pharmacy_instructions_no_update BEFORE UPDATE ON pharmacy_instructions
BEGIN SELECT RAISE(ABORT,'append_only'); END;
CREATE TRIGGER pharmacy_instructions_no_delete BEFORE DELETE ON pharmacy_instructions
BEGIN SELECT RAISE(ABORT,'append_only'); END;
CREATE TRIGGER pharmacy_instructions_open BEFORE INSERT ON pharmacy_instructions
WHEN EXISTS (SELECT 1 FROM pharmacy_instruction_versions
             WHERE owner_kind=NEW.owner_kind AND owner_id=NEW.owner_id AND version=NEW.version)
BEGIN SELECT RAISE(ABORT,'sealed_instructions'); END;

CREATE TABLE pharmacy_instruction_targets (
    owner_kind TEXT NOT NULL,
    owner_id INTEGER NOT NULL,
    version INTEGER NOT NULL,
    ordinal INTEGER NOT NULL,
    target_no INTEGER NOT NULL CHECK (target_no BETWEEN 1 AND 60),
    scope TEXT NOT NULL CHECK (scope IN ('prescription','rp','line','group','mix')),
    number INTEGER NOT NULL,
    PRIMARY KEY (owner_kind,owner_id,version,ordinal,target_no),
    UNIQUE (owner_kind,owner_id,version,ordinal,scope,number),
    FOREIGN KEY (owner_kind,owner_id,version,ordinal)
        REFERENCES pharmacy_instructions(owner_kind,owner_id,version,ordinal),
    CHECK (CASE scope WHEN 'prescription' THEN number=0
                      WHEN 'group' THEN number BETWEEN 1 AND 20
                      WHEN 'mix' THEN number BETWEEN 1 AND 20
                      ELSE number BETWEEN 1 AND 60 END)
);
CREATE TRIGGER pharmacy_instruction_targets_no_update BEFORE UPDATE ON pharmacy_instruction_targets
BEGIN SELECT RAISE(ABORT,'append_only'); END;
CREATE TRIGGER pharmacy_instruction_targets_no_delete BEFORE DELETE ON pharmacy_instruction_targets
BEGIN SELECT RAISE(ABORT,'append_only'); END;
CREATE TRIGGER pharmacy_instruction_targets_open BEFORE INSERT ON pharmacy_instruction_targets
WHEN EXISTS (SELECT 1 FROM pharmacy_instruction_versions
             WHERE owner_kind=NEW.owner_kind AND owner_id=NEW.owner_id AND version=NEW.version)
BEGIN SELECT RAISE(ABORT,'sealed_instructions'); END;

CREATE TRIGGER pharmacy_instruction_versions_seal BEFORE INSERT ON pharmacy_instruction_versions
WHEN EXISTS (SELECT 1 FROM pharmacy_instruction_versions
             WHERE owner_kind=NEW.owner_kind AND owner_id=NEW.owner_id AND version=NEW.version)
  OR (NEW.owner_kind='prescription' AND NOT EXISTS (
      SELECT 1 FROM pharmacy_prescriptions WHERE prescription_id=NEW.owner_id
        AND patient_id=NEW.patient_id AND version=NEW.version AND voided_at IS NULL))
  OR (NEW.owner_kind='dispensing' AND NOT EXISTS (
      SELECT 1 FROM pharmacy_dispensing_sources WHERE read_source_id=NEW.owner_id
        AND patient_id=NEW.patient_id AND version=NEW.version AND state!='voided'))
  OR (SELECT count(*) FROM pharmacy_instructions
      WHERE owner_kind=NEW.owner_kind AND owner_id=NEW.owner_id AND version=NEW.version)!=NEW.instruction_count
  OR EXISTS (SELECT 1 FROM pharmacy_instructions i
             WHERE i.owner_kind=NEW.owner_kind AND i.owner_id=NEW.owner_id AND i.version=NEW.version
               AND (i.ordinal>NEW.instruction_count OR NOT EXISTS (
                   SELECT 1 FROM pharmacy_instruction_targets t
                   WHERE t.owner_kind=i.owner_kind AND t.owner_id=i.owner_id AND t.version=i.version
                     AND t.ordinal=i.ordinal AND t.target_no=1)))
BEGIN SELECT RAISE(ABORT,'invalid_instruction_version'); END;

CREATE TRIGGER pharmacy_prescriptions_instructions_set AFTER INSERT ON pharmacy_instruction_versions
WHEN NEW.owner_kind='prescription'
BEGIN UPDATE pharmacy_prescriptions SET instruction_version=NEW.version WHERE prescription_id=NEW.owner_id; END;
CREATE TRIGGER pharmacy_prescriptions_instructions_guard BEFORE UPDATE OF instruction_version ON pharmacy_prescriptions
WHEN NEW.instruction_version IS NOT OLD.instruction_version AND (
    NEW.instruction_version IS NOT NEW.version OR NOT EXISTS (
        SELECT 1 FROM pharmacy_instruction_versions WHERE owner_kind='prescription' AND owner_id=NEW.prescription_id
        AND patient_id=NEW.patient_id AND version=NEW.instruction_version))
BEGIN SELECT RAISE(ABORT,'invalid_instruction_reference'); END;
