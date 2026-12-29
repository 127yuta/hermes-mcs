-- 生活場面の分担と特定日だけの変更。基本欄や訪問予定から過去を補わない。
CREATE TABLE pharmacy_life_rules (
    rule_id INTEGER PRIMARY KEY,
    patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
    version INTEGER NOT NULL CHECK(version>0),
    supersedes INTEGER UNIQUE REFERENCES pharmacy_life_rules(rule_id),
    starts_on TEXT NOT NULL CHECK(date(starts_on) IS starts_on),
    ends_on TEXT NOT NULL CHECK(ends_on='' OR (date(ends_on) IS ends_on AND starts_on<=ends_on)),
    weekdays TEXT NOT NULL CHECK(json_valid(weekdays) AND json_type(weekdays)='array'),
    scene TEXT NOT NULL CHECK(scene IN ('breakfast','lunch','dinner','bedtime','waking','daycare','other')),
    time_band TEXT NOT NULL CHECK(time_band IN ('morning','noon','evening','night','irregular','unknown','clock')),
    at_time TEXT NOT NULL,
    place TEXT NOT NULL CHECK(length(trim(place)) BETWEEN 1 AND 80),
    role TEXT NOT NULL CHECK(role IN ('prepare','carry','remind','assist','check','unknown','none')),
    supporter_kind TEXT NOT NULL CHECK(supporter_kind IN ('patient','keyperson','facility','organization','unknown','none')),
    supporter_id INTEGER,
    supporter TEXT NOT NULL CHECK(length(supporter)<=400),
    external_id INTEGER REFERENCES external_visits(external_id),
    external_version INTEGER,
    fact_id INTEGER REFERENCES pharmacy_hearing_facts(fact_id),
    fact_version INTEGER,
    source TEXT NOT NULL CHECK(length(source)<=200),
    actor_staff_id INTEGER NOT NULL REFERENCES staff(staff_id),
    created_at REAL NOT NULL,
    CHECK((fact_id IS NULL)=(fact_version IS NULL) AND (external_id IS NULL)=(external_version IS NULL)),
    CHECK((supersedes IS NULL)=(version=1) AND (supporter_id IS NULL)=(supporter_kind IN ('unknown','none')))
);
CREATE INDEX pharmacy_life_rules_period ON pharmacy_life_rules(patient_id,starts_on,ends_on);
CREATE TRIGGER pharmacy_life_rules_links BEFORE INSERT ON pharmacy_life_rules
WHEN (NEW.supersedes IS NOT NULL AND NOT EXISTS(
    SELECT 1 FROM pharmacy_life_rules WHERE rule_id=NEW.supersedes AND patient_id=NEW.patient_id AND version=NEW.version-1))
  OR (NEW.fact_id IS NOT NULL AND NOT EXISTS(
    SELECT 1 FROM pharmacy_hearing_facts WHERE patient_id=NEW.patient_id AND fact_id=NEW.fact_id AND version=NEW.fact_version))
BEGIN SELECT RAISE(ABORT, 'patient_mismatch'); END;
CREATE TRIGGER pharmacy_life_rules_no_update BEFORE UPDATE ON pharmacy_life_rules
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER pharmacy_life_rules_no_delete BEFORE DELETE ON pharmacy_life_rules
BEGIN SELECT RAISE(ABORT, 'append_only'); END;

CREATE TABLE pharmacy_life_exceptions (
    exception_id INTEGER PRIMARY KEY,
    patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
    version INTEGER NOT NULL CHECK(version>0),
    supersedes INTEGER UNIQUE REFERENCES pharmacy_life_exceptions(exception_id),
    rule_id INTEGER NOT NULL REFERENCES pharmacy_life_rules(rule_id),
    rule_version INTEGER NOT NULL CHECK(rule_version>0),
    day TEXT NOT NULL CHECK(date(day) IS day),
    starts_at TEXT NOT NULL,
    ends_at TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('closed','away','absent','discharge','move','change','other')),
    status TEXT NOT NULL CHECK(status IN ('confirmed','planned','cancelled')),
    reason TEXT NOT NULL CHECK(length(trim(reason)) BETWEEN 1 AND 200),
    fact_id INTEGER REFERENCES pharmacy_hearing_facts(fact_id),
    fact_version INTEGER,
    actor_staff_id INTEGER NOT NULL REFERENCES staff(staff_id),
    created_at REAL NOT NULL,
    CHECK((supersedes IS NULL)=(version=1) AND (fact_id IS NULL)=(fact_version IS NULL))
);
CREATE INDEX pharmacy_life_exceptions_day ON pharmacy_life_exceptions(patient_id,day,rule_id);
CREATE TRIGGER pharmacy_life_exceptions_links BEFORE INSERT ON pharmacy_life_exceptions
WHEN NOT EXISTS(SELECT 1 FROM pharmacy_life_rules WHERE rule_id=NEW.rule_id AND patient_id=NEW.patient_id AND version=NEW.rule_version)
  OR (NEW.supersedes IS NOT NULL AND NOT EXISTS(
    SELECT 1 FROM pharmacy_life_exceptions WHERE exception_id=NEW.supersedes AND patient_id=NEW.patient_id
    AND rule_id=NEW.rule_id AND day=NEW.day AND version=NEW.version-1))
  OR (NEW.fact_id IS NOT NULL AND NOT EXISTS(
    SELECT 1 FROM pharmacy_hearing_facts WHERE patient_id=NEW.patient_id AND fact_id=NEW.fact_id AND version=NEW.fact_version))
BEGIN SELECT RAISE(ABORT, 'patient_mismatch'); END;
CREATE TRIGGER pharmacy_life_exceptions_no_update BEFORE UPDATE ON pharmacy_life_exceptions
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER pharmacy_life_exceptions_no_delete BEFORE DELETE ON pharmacy_life_exceptions
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
