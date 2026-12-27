-- 提案以外の介入は既存の確定済み訪問記録に明示的に結ぶ。提案起点の表は変更せず互換性を維持する。
CREATE TABLE pharmacy_record_intervention_outcomes (
    outcome_id INTEGER PRIMARY KEY,
    patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
    record_id INTEGER NOT NULL REFERENCES pharmacy_visit_records(record_id),
    record_version INTEGER NOT NULL CHECK (record_version > 0),
    prescription_id INTEGER REFERENCES pharmacy_prescriptions(prescription_id),
    position INTEGER CHECK (position BETWEEN 1 AND 60),
    drug_name TEXT NOT NULL CHECK (length(trim(drug_name)) BETWEEN 1 AND 180),
    version INTEGER NOT NULL CHECK (version > 0),
    kind TEXT NOT NULL CHECK (kind IN ('use','assessment')),
    result TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    precision TEXT NOT NULL CHECK (precision IN ('minute','day','unknown')),
    source_kind TEXT NOT NULL DEFAULT 'unknown' CHECK (source_kind IN ('direct','reported','quote','unknown')),
    use_id INTEGER REFERENCES pharmacy_record_intervention_outcomes(outcome_id),
    informant TEXT NOT NULL CHECK (length(trim(informant)) BETWEEN 1 AND 100),
    evidence TEXT NOT NULL CHECK (length(trim(evidence)) BETWEEN 1 AND 1000),
    item TEXT NOT NULL CHECK (length(item) <= 100),
    value TEXT NOT NULL CHECK (length(value) <= 200),
    unit TEXT NOT NULL CHECK (length(unit) <= 40),
    scale TEXT NOT NULL CHECK (length(scale) <= 100),
    carryover_id INTEGER REFERENCES visit_carryovers(carryover_id),
    supersedes INTEGER UNIQUE REFERENCES pharmacy_record_intervention_outcomes(outcome_id),
    reason TEXT NOT NULL CHECK (length(reason) <= 200),
    review_on TEXT NOT NULL DEFAULT ''
        CHECK (review_on='' OR review_on GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    actor INTEGER NOT NULL REFERENCES staff(staff_id),
    created_at REAL NOT NULL,
    UNIQUE (record_id, version),
    CHECK ((prescription_id IS NULL) = (position IS NULL)),
    CHECK ((supersedes IS NULL) = (reason = '')),
    CHECK ((kind='use' AND result IN ('used','unused','unknown')) OR
           (kind='assessment' AND result IN ('better','same','worse','uncertain') AND item<>''
            AND (value<>'' OR result='uncertain'))),
    CHECK (use_id IS NULL OR kind='assessment' OR (kind='use' AND result='used' AND source_kind IN ('reported','quote'))),
    CHECK (kind='use' OR precision='minute'),
    CHECK ((precision='unknown' AND observed_at='') OR
           (precision='day' AND length(observed_at)=10) OR
           (precision='minute' AND length(observed_at)=16))
);
CREATE INDEX pharmacy_record_intervention_outcomes_patient
    ON pharmacy_record_intervention_outcomes(patient_id,record_id,outcome_id);
CREATE INDEX pharmacy_record_intervention_outcomes_carryover
    ON pharmacy_record_intervention_outcomes(carryover_id);
CREATE TRIGGER pharmacy_record_intervention_outcomes_append_only_update
    BEFORE UPDATE ON pharmacy_record_intervention_outcomes
BEGIN SELECT RAISE(ABORT,'append_only'); END;
CREATE TRIGGER pharmacy_record_intervention_outcomes_append_only_delete
    BEFORE DELETE ON pharmacy_record_intervention_outcomes
BEGIN SELECT RAISE(ABORT,'append_only'); END;

-- 確定訪問記録に結んだ介入回と実施者。入力者や過去の記録から補完しない。
CREATE TABLE pharmacy_record_intervention_rounds (
    round_id INTEGER PRIMARY KEY,
    patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
    record_id INTEGER NOT NULL REFERENCES pharmacy_visit_records(record_id),
    record_version INTEGER NOT NULL CHECK (record_version > 0),
    history_version INTEGER NOT NULL CHECK (history_version >= 0),
    supersedes INTEGER UNIQUE REFERENCES pharmacy_record_intervention_rounds(round_id),
    version INTEGER NOT NULL CHECK (version > 0),
    effective_on TEXT NOT NULL CHECK (length(effective_on)=10),
    implemented_on TEXT NOT NULL CHECK (length(implemented_on) IN (0,10)),
    state TEXT NOT NULL CHECK (state IN ('done','partial','unused','cancelled')),
    performers TEXT NOT NULL CHECK (json_array_length(performers)>0),
    use_ids TEXT NOT NULL CHECK (json_valid(use_ids)),
    excluded_assessments TEXT NOT NULL CHECK (json_valid(excluded_assessments)),
    purpose TEXT NOT NULL CHECK (length(trim(purpose)) BETWEEN 1 AND 300),
    review_on TEXT NOT NULL CHECK (length(review_on) IN (0,10)),
    closed_on TEXT NOT NULL CHECK (length(closed_on) IN (0,10)),
    closure TEXT NOT NULL CHECK (closure IN ('','hospital','transfer','finished','other')),
    reason TEXT NOT NULL CHECK (length(reason)<=300),
    actor INTEGER NOT NULL REFERENCES staff(staff_id),
    created_at REAL NOT NULL,
    CHECK ((closed_on='')=(closure='')),
    CHECK ((supersedes IS NULL)=(version=1))
);
CREATE INDEX pharmacy_record_intervention_rounds_patient
    ON pharmacy_record_intervention_rounds(patient_id,record_id,round_id);
CREATE INDEX pharmacy_record_intervention_rounds_day
    ON pharmacy_record_intervention_rounds(effective_on,implemented_on);
CREATE TRIGGER pharmacy_record_intervention_rounds_append_only_update
    BEFORE UPDATE ON pharmacy_record_intervention_rounds
BEGIN SELECT RAISE(ABORT,'append_only'); END;
CREATE TRIGGER pharmacy_record_intervention_rounds_append_only_delete
    BEFORE DELETE ON pharmacy_record_intervention_rounds
BEGIN SELECT RAISE(ABORT,'append_only'); END;
