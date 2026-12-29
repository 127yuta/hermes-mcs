-- 分担の履行・使用記録との明示対応。ここで服用を作らない。
CREATE TABLE pharmacy_life_events (
    event_id INTEGER PRIMARY KEY,
    patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
    version INTEGER NOT NULL CHECK(version>0),
    supersedes INTEGER UNIQUE REFERENCES pharmacy_life_events(event_id),
    prescription_id INTEGER NOT NULL REFERENCES pharmacy_prescriptions(prescription_id),
    prescription_version INTEGER NOT NULL CHECK(prescription_version>0),
    position INTEGER NOT NULL CHECK(position BETWEEN 1 AND 60),
    day TEXT NOT NULL CHECK(date(day) IS day),
    timing TEXT NOT NULL CHECK(timing IN ('morning','noon','evening','bedtime','waking','prn','unknown')),
    kind TEXT NOT NULL CHECK(kind IN ('prepare','carry','assist','use')),
    rule_id INTEGER REFERENCES pharmacy_life_rules(rule_id),
    rule_version INTEGER,
    outcome_id INTEGER REFERENCES pharmacy_intervention_outcomes(outcome_id),
    outcome_version INTEGER,
    source TEXT NOT NULL CHECK(length(trim(source)) BETWEEN 1 AND 200),
    cancelled INTEGER NOT NULL CHECK(cancelled IN (0,1)),
    actor_staff_id INTEGER NOT NULL REFERENCES staff(staff_id),
    created_at REAL NOT NULL,
    CHECK((supersedes IS NULL)=(version=1) AND (supersedes IS NOT NULL OR cancelled=0)),
    CHECK((rule_id IS NULL)=(rule_version IS NULL)),
    CHECK((outcome_id IS NULL)=(outcome_version IS NULL) AND (kind='use')=(outcome_id IS NOT NULL))
);
CREATE INDEX pharmacy_life_events_day ON pharmacy_life_events(patient_id,day,prescription_id,position);
CREATE INDEX pharmacy_life_events_use ON pharmacy_life_events(patient_id,outcome_id);
CREATE TRIGGER pharmacy_life_events_links BEFORE INSERT ON pharmacy_life_events
WHEN NOT EXISTS(SELECT 1 FROM pharmacy_prescriptions WHERE prescription_id=NEW.prescription_id AND patient_id=NEW.patient_id)
  OR (NEW.supersedes IS NOT NULL AND NOT EXISTS(
    SELECT 1 FROM pharmacy_life_events WHERE event_id=NEW.supersedes AND patient_id=NEW.patient_id
    AND prescription_id=NEW.prescription_id AND prescription_version=NEW.prescription_version
    AND position=NEW.position AND day=NEW.day AND version=NEW.version-1 AND cancelled=0))
  OR (NEW.rule_id IS NOT NULL AND NOT EXISTS(
    SELECT 1 FROM pharmacy_life_rules WHERE patient_id=NEW.patient_id AND rule_id=NEW.rule_id AND version=NEW.rule_version))
  OR (NEW.outcome_id IS NOT NULL AND NOT EXISTS(
    SELECT 1 FROM pharmacy_intervention_outcomes WHERE patient_id=NEW.patient_id AND outcome_id=NEW.outcome_id
    AND version=NEW.outcome_version AND prescription_id=NEW.prescription_id AND position=NEW.position AND kind='use'))
BEGIN SELECT RAISE(ABORT, 'patient_mismatch'); END;
CREATE TRIGGER pharmacy_life_events_no_update BEFORE UPDATE ON pharmacy_life_events
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER pharmacy_life_events_no_delete BEFORE DELETE ON pharmacy_life_events
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
