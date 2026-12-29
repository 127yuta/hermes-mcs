-- 患者宅での現認と申告。対象行は選択時の版と内容を固定し、訂正は新しい観察に限る。
CREATE TABLE pharmacy_home_observations (
    observation_id INTEGER PRIMARY KEY,
    patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
    visit_id INTEGER NOT NULL REFERENCES visits(visit_id),
    visit_version INTEGER NOT NULL CHECK(visit_version>0),
    version INTEGER NOT NULL CHECK(version>0),
    actor_staff_id INTEGER NOT NULL REFERENCES staff(staff_id),
    observed_at TEXT NOT NULL,
    precision TEXT NOT NULL CHECK(precision IN ('minute','day','unknown')),
    created_at REAL NOT NULL,
    source TEXT NOT NULL CHECK(source IN ('direct','self','family','facility','unknown')),
    place_kind TEXT NOT NULL CHECK(place_kind IN ('calendar','bag','box','other')),
    place TEXT NOT NULL CHECK(length(trim(place)) BETWEEN 1 AND 80),
    starts_on TEXT NOT NULL,
    ends_on TEXT NOT NULL,
    timing TEXT NOT NULL CHECK(timing IN ('morning','noon','evening','bedtime','waking','prn','unknown')),
    result TEXT NOT NULL CHECK(result IN ('set','empty','unclear')),
    note TEXT NOT NULL CHECK(length(note)<=300),
    supersedes INTEGER UNIQUE REFERENCES pharmacy_home_observations(observation_id),
    reason TEXT NOT NULL CHECK(length(reason)<=200),
    cancelled INTEGER NOT NULL CHECK(cancelled IN (0,1)),
    targets TEXT NOT NULL CHECK(json_valid(targets) AND json_type(targets)='array'),
    CHECK((starts_on='' AND ends_on='') OR (date(starts_on) IS starts_on AND date(ends_on) IS ends_on AND starts_on<=ends_on)),
    CHECK((supersedes IS NULL AND version=1 AND cancelled=0) OR
          (supersedes IS NOT NULL AND version>1 AND length(trim(reason))>0))
);
CREATE INDEX pharmacy_home_observations_period ON pharmacy_home_observations(patient_id,ends_on,starts_on);
CREATE INDEX pharmacy_home_observations_visit ON pharmacy_home_observations(patient_id,visit_id);
CREATE TRIGGER pharmacy_home_observations_links BEFORE INSERT ON pharmacy_home_observations
WHEN NOT EXISTS(SELECT 1 FROM visits WHERE patient_id=NEW.patient_id AND visit_id=NEW.visit_id
                AND version=NEW.visit_version AND status!='cancelled')
  OR (NEW.supersedes IS NOT NULL AND NOT EXISTS(
    SELECT 1 FROM pharmacy_home_observations WHERE observation_id=NEW.supersedes
    AND patient_id=NEW.patient_id AND visit_id=NEW.visit_id AND version=NEW.version-1 AND cancelled=0))
BEGIN SELECT RAISE(ABORT, 'patient_mismatch'); END;
CREATE TRIGGER pharmacy_home_observations_no_update BEFORE UPDATE ON pharmacy_home_observations
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER pharmacy_home_observations_no_delete BEFORE DELETE ON pharmacy_home_observations
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
