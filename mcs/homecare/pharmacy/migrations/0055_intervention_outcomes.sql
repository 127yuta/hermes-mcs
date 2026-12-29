-- 処方行は訂正のたびに作り直される。行番号に加えて処方の版と当時の薬名を残す。
CREATE TABLE pharmacy_intervention_outcomes (
    outcome_id INTEGER PRIMARY KEY,
    patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
    inquiry_id INTEGER NOT NULL REFERENCES pharmacy_inquiries(inquiry_id),
    inquiry_version INTEGER NOT NULL CHECK (inquiry_version > 0),
    target_version INTEGER CHECK (target_version > 0),
    reflection_version INTEGER CHECK (reflection_version > 0),
    prescription_id INTEGER REFERENCES pharmacy_prescriptions(prescription_id),
    position INTEGER CHECK (position BETWEEN 1 AND 60),
    drug_name TEXT NOT NULL CHECK (length(drug_name) <= 180),
    version INTEGER NOT NULL CHECK (version > 0),
    kind TEXT NOT NULL CHECK (kind IN ('scope','use','assessment')),
    result TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    precision TEXT NOT NULL CHECK (precision IN ('minute','day','unknown')),
    source_kind TEXT NOT NULL DEFAULT 'unknown' CHECK (source_kind IN ('direct','reported','quote','unknown')),
    use_id INTEGER REFERENCES pharmacy_intervention_outcomes(outcome_id),
    informant TEXT NOT NULL CHECK (length(trim(informant)) BETWEEN 1 AND 100),
    evidence TEXT NOT NULL CHECK (length(trim(evidence)) BETWEEN 1 AND 1000),
    item TEXT NOT NULL CHECK (length(item) <= 100),
    value TEXT NOT NULL CHECK (length(value) <= 200),
    unit TEXT NOT NULL CHECK (length(unit) <= 40),
    scale TEXT NOT NULL CHECK (length(scale) <= 100),
    carryover_id INTEGER REFERENCES visit_carryovers(carryover_id),
    supersedes INTEGER UNIQUE REFERENCES pharmacy_intervention_outcomes(outcome_id),
    reason TEXT NOT NULL CHECK (length(reason) <= 200),
    actor INTEGER NOT NULL REFERENCES staff(staff_id),
    created_at REAL NOT NULL,
    UNIQUE (inquiry_id, version),
    CHECK ((prescription_id IS NULL) = (position IS NULL)),
    CHECK ((supersedes IS NULL) = (reason = '')),
    CHECK ((kind='scope' AND result IN ('included','excluded','unknown')) OR
           (kind='use' AND result IN ('used','unused','unknown')) OR
           (kind='assessment' AND result IN ('better','same','worse','uncertain') AND item<>''
            AND (value<>'' OR result='uncertain'))),
    CHECK (use_id IS NULL OR kind='assessment' OR (kind='use' AND result='used' AND source_kind IN ('reported','quote'))),
    CHECK (kind='use' OR precision='minute'),
    CHECK ((precision='unknown' AND observed_at='') OR
           (precision='day' AND length(observed_at)=10) OR
           (precision='minute' AND length(observed_at)=16))
);
CREATE INDEX pharmacy_intervention_outcomes_patient ON pharmacy_intervention_outcomes(patient_id,inquiry_id,outcome_id);
CREATE INDEX pharmacy_intervention_outcomes_carryover ON pharmacy_intervention_outcomes(carryover_id);
CREATE TRIGGER pharmacy_intervention_outcomes_append_only_update BEFORE UPDATE ON pharmacy_intervention_outcomes
BEGIN SELECT RAISE(ABORT,'append_only'); END;
CREATE TRIGGER pharmacy_intervention_outcomes_append_only_delete BEFORE DELETE ON pharmacy_intervention_outcomes
BEGIN SELECT RAISE(ABORT,'append_only'); END;
