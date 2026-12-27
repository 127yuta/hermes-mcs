-- One receipt per explicit choice. Text stays in the ordinary destination.
CREATE TABLE pharmacy_hearing_uses (
  use_id INTEGER PRIMARY KEY,
  operation_id TEXT NOT NULL UNIQUE CHECK(length(operation_id) BETWEEN 16 AND 80),
  request_digest TEXT NOT NULL CHECK(length(request_digest)=64),
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  visit_id INTEGER NOT NULL REFERENCES visits(visit_id),
  visit_version INTEGER NOT NULL,
  fact_id INTEGER NOT NULL REFERENCES pharmacy_hearing_facts(fact_id),
  fact_version INTEGER NOT NULL,
  wish_id INTEGER NOT NULL,
  start INTEGER NOT NULL CHECK(start>=0),
  end INTEGER NOT NULL CHECK(end>start),
  purpose TEXT NOT NULL CHECK(purpose IN ('record','profile','carryover','plan','doctor','care_manager')),
  target_id INTEGER NOT NULL,
  target_version INTEGER NOT NULL,
  field TEXT NOT NULL,
  recipient_organization_id INTEGER,
  recipient_contact_id INTEGER,
  recipient_relation TEXT,
  status TEXT NOT NULL CHECK(status IN ('saved','rejected')),
  offset INTEGER NOT NULL,
  length INTEGER NOT NULL,
  inserted_digest TEXT NOT NULL,
  field_digest TEXT NOT NULL,
  actor INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL
);
CREATE INDEX pharmacy_hearing_uses_fact ON pharmacy_hearing_uses(patient_id,fact_id,use_id);
CREATE INDEX pharmacy_hearing_uses_visit ON pharmacy_hearing_uses(patient_id,visit_id,use_id);
CREATE INDEX pharmacy_hearing_uses_target ON pharmacy_hearing_uses(purpose,target_id,field);
CREATE TRIGGER pharmacy_hearing_uses_append_only_update BEFORE UPDATE ON pharmacy_hearing_uses
BEGIN SELECT RAISE(ABORT,'append_only'); END;
CREATE TRIGGER pharmacy_hearing_uses_append_only_delete BEFORE DELETE ON pharmacy_hearing_uses
BEGIN SELECT RAISE(ABORT,'append_only'); END;
