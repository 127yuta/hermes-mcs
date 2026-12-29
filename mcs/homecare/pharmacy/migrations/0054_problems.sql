-- A pharmacist's assessment and the references they chose. Source text stays with the source.
CREATE TABLE pharmacy_problems (
  problem_id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  title TEXT NOT NULL CHECK(length(trim(title)) BETWEEN 1 AND 80),
  assessment TEXT NOT NULL CHECK(length(trim(assessment)) BETWEEN 1 AND 1000),
  started_on TEXT NOT NULL,
  precision TEXT NOT NULL CHECK(precision IN ('day','month','unknown')),
  assignee INTEGER NOT NULL REFERENCES staff(staff_id),
  status TEXT NOT NULL CHECK(status IN ('tracking','closed')),
  reason TEXT NOT NULL CHECK(length(reason)<=200),
  version INTEGER NOT NULL DEFAULT 1,
  created_by INTEGER NOT NULL REFERENCES staff(staff_id),
  updated_by INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  CHECK ((status='closed')=(length(trim(reason))>0)),
  CHECK ((precision='unknown' AND started_on='') OR
         (precision='month' AND length(started_on)=7) OR
         (precision='day' AND length(started_on)=10))
);
CREATE INDEX pharmacy_problems_patient ON pharmacy_problems(patient_id,status,problem_id);
CREATE TRIGGER pharmacy_problems_owner BEFORE UPDATE OF patient_id,created_at,created_by ON pharmacy_problems
BEGIN SELECT RAISE(ABORT,'append_only'); END;

-- Each assessment and state transition remains available even after reopening.
CREATE TABLE pharmacy_problem_revisions (
  revision_id INTEGER PRIMARY KEY,
  problem_id INTEGER NOT NULL REFERENCES pharmacy_problems(problem_id),
  version INTEGER NOT NULL,
  action TEXT NOT NULL CHECK(action IN ('create','update','close','reopen')),
  snapshot_json TEXT NOT NULL,
  created_at REAL NOT NULL,
  UNIQUE(problem_id,version)
);
CREATE TRIGGER pharmacy_problem_revisions_update BEFORE UPDATE ON pharmacy_problem_revisions
BEGIN SELECT RAISE(ABORT,'append_only'); END;
CREATE TRIGGER pharmacy_problem_revisions_delete BEFORE DELETE ON pharmacy_problem_revisions
BEGIN SELECT RAISE(ABORT,'append_only'); END;

CREATE TABLE pharmacy_problem_links (
  link_id INTEGER PRIMARY KEY,
  problem_id INTEGER NOT NULL REFERENCES pharmacy_problems(problem_id),
  kind TEXT NOT NULL CHECK(kind IN ('visit','record','prescription','inquiry','carryover','post')),
  source_id INTEGER NOT NULL CHECK(source_id>0),
  row_key INTEGER NOT NULL CHECK(row_key>=0),
  source_version TEXT NOT NULL CHECK(length(source_version)>0),
  relation TEXT NOT NULL CHECK(relation IN ('observation','prescription','action','review')),
  occurred TEXT NOT NULL,
  recorded TEXT NOT NULL,
  created_by INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL,
  removed_by INTEGER REFERENCES staff(staff_id),
  removed_at REAL,
  updated_at REAL NOT NULL,
  version INTEGER NOT NULL DEFAULT 1,
  CHECK ((removed_at IS NULL)=(removed_by IS NULL)),
  CHECK ((kind IN ('post','prescription'))=(row_key>0))
);
CREATE UNIQUE INDEX pharmacy_problem_links_live ON pharmacy_problem_links(problem_id,kind,source_id,row_key)
  WHERE removed_at IS NULL;
CREATE INDEX pharmacy_problem_links_events ON pharmacy_problem_links(problem_id,occurred,link_id) WHERE removed_at IS NULL;
CREATE INDEX pharmacy_problem_links_recorded ON pharmacy_problem_links(problem_id,recorded,link_id) WHERE removed_at IS NULL;
CREATE TRIGGER pharmacy_problem_links_owner BEFORE UPDATE OF problem_id,kind,source_id,row_key,source_version,
  relation,occurred,recorded,created_by,created_at ON pharmacy_problem_links
BEGIN SELECT RAISE(ABORT,'append_only'); END;
