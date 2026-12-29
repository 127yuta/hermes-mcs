-- A method choice or an answer for one exact source scope. No copied task or patient profile.
CREATE TABLE pharmacy_onsite_checks (
    check_id INTEGER PRIMARY KEY,
    patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
    visit_id INTEGER NOT NULL REFERENCES visits(visit_id),
    visit_version INTEGER NOT NULL CHECK(visit_version>0),
    actor INTEGER NOT NULL REFERENCES staff(staff_id),
    scope_key TEXT NOT NULL CHECK(length(scope_key)=64),
    source_kind TEXT NOT NULL CHECK(source_kind IN ('carryover','outcome','observation','state')),
    source_id TEXT NOT NULL CHECK(length(source_id) BETWEEN 1 AND 128),
    source_version TEXT NOT NULL CHECK(length(source_version) BETWEEN 1 AND 128),
    version INTEGER NOT NULL CHECK(version>0),
    action TEXT NOT NULL CHECK(action IN ('plan','checked','missed','other','reopen')),
    methods TEXT NOT NULL CHECK(json_valid(methods) AND json_type(methods)='array' AND json_array_length(methods)>0),
    completed TEXT NOT NULL CHECK(json_valid(completed) AND json_type(completed)='array'),
    reason TEXT NOT NULL CHECK(length(reason)<=200),
    note TEXT NOT NULL CHECK(length(note)<=200),
    carryover_id INTEGER REFERENCES visit_carryovers(carryover_id),
    created_at REAL NOT NULL,
    UNIQUE(visit_id,scope_key,version)
);
CREATE INDEX pharmacy_onsite_checks_patient ON pharmacy_onsite_checks(patient_id,visit_id);
CREATE TRIGGER pharmacy_onsite_checks_links BEFORE INSERT ON pharmacy_onsite_checks
WHEN NOT EXISTS(SELECT 1 FROM visits WHERE visit_id=NEW.visit_id AND patient_id=NEW.patient_id
                AND version=NEW.visit_version AND staff_id=NEW.actor AND status!='cancelled')
  OR NEW.version != 1+COALESCE((SELECT max(version) FROM pharmacy_onsite_checks
                                WHERE visit_id=NEW.visit_id AND scope_key=NEW.scope_key),0)
  OR (NEW.carryover_id IS NOT NULL AND NOT EXISTS(SELECT 1 FROM visit_carryovers
      WHERE carryover_id=NEW.carryover_id AND patient_id=NEW.patient_id))
BEGIN SELECT RAISE(ABORT,'patient_mismatch'); END;
CREATE TRIGGER pharmacy_onsite_checks_no_update BEFORE UPDATE ON pharmacy_onsite_checks
BEGIN SELECT RAISE(ABORT,'append_only'); END;
CREATE TRIGGER pharmacy_onsite_checks_no_delete BEFORE DELETE ON pharmacy_onsite_checks
BEGIN SELECT RAISE(ABORT,'append_only'); END;
