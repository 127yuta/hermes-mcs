-- One selected span in an existing record. No copy of the original words.
CREATE TABLE pharmacy_hearing_facts (
  fact_id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  visit_id INTEGER NOT NULL REFERENCES visits(visit_id),
  visit_date TEXT NOT NULL,
  visit_version INTEGER NOT NULL CHECK (visit_version>0),
  source_kind TEXT NOT NULL CHECK (source_kind IN ('memo','record','contact','observation')),
  source_id INTEGER NOT NULL CHECK (source_id>0),
  source_version INTEGER NOT NULL CHECK (source_version>0),
  field TEXT NOT NULL,
  start INTEGER NOT NULL CHECK (start>=0),
  end INTEGER NOT NULL CHECK (end>start),
  source_digest TEXT NOT NULL CHECK (length(source_digest)=64),
  speaker TEXT NOT NULL CHECK (speaker IN ('patient','family','staff','other','unknown')),
  speaker_name TEXT NOT NULL CHECK (length(speaker_name)<=60),
  subject TEXT NOT NULL CHECK (subject IN ('patient','family','staff','other','unknown')),
  subject_name TEXT NOT NULL CHECK (length(subject_name)<=60),
  kind TEXT NOT NULL CHECK (kind IN ('statement','observation','plan','assessment')),
  certainty TEXT NOT NULL CHECK (certainty IN ('direct','reported','unknown')),
  observed_on TEXT NOT NULL,
  starts_on TEXT NOT NULL,
  ends_on TEXT NOT NULL,
  purposes TEXT NOT NULL CHECK (json_valid(purposes) AND json_type(purposes)='array'),
  actor INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL,
  supersedes INTEGER UNIQUE REFERENCES pharmacy_hearing_facts(fact_id),
  supplements INTEGER REFERENCES pharmacy_hearing_facts(fact_id),
  version INTEGER NOT NULL CHECK (version>0),
  withdrawn INTEGER NOT NULL CHECK (withdrawn IN (0,1)),
  reason TEXT NOT NULL CHECK (length(reason)<=200),
  identity_key TEXT NOT NULL UNIQUE CHECK (length(identity_key)=64),
  CHECK ((supersedes IS NULL)=(version=1)),
  CHECK (withdrawn=0 OR supersedes IS NOT NULL),
  CHECK (supersedes IS NULL OR reason<>''),
  CHECK (starts_on='' OR ends_on='' OR ends_on>=starts_on)
);
CREATE INDEX pharmacy_hearing_facts_visit ON pharmacy_hearing_facts(patient_id,visit_id,fact_id);
CREATE INDEX pharmacy_hearing_facts_origin ON pharmacy_hearing_facts(patient_id,source_kind,source_id,source_version);
CREATE TRIGGER pharmacy_hearing_facts_append_only_update BEFORE UPDATE ON pharmacy_hearing_facts
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER pharmacy_hearing_facts_append_only_delete BEFORE DELETE ON pharmacy_hearing_facts
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
