-- 観察の確認、前提変更の見直し、相違の整理、普段の選択。原文は複製せず、対象と版を保持する。
CREATE TABLE pharmacy_state_reviews (
    review_id INTEGER PRIMARY KEY,
    patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
    kind TEXT NOT NULL CHECK (kind IN ('confirm','review','resolve','baseline')),
    subject_key TEXT NOT NULL CHECK (length(subject_key)=64),
    version INTEGER NOT NULL CHECK (version>0),
    item TEXT NOT NULL CHECK (length(trim(item)) BETWEEN 1 AND 64),
    sources TEXT NOT NULL CHECK (json_valid(sources) AND json_type(sources)='array' AND json_array_length(sources)>0),
    scope TEXT NOT NULL CHECK (json_valid(scope) AND json_type(scope)='object'),
    decision TEXT NOT NULL,
    reason TEXT NOT NULL CHECK (length(reason)<=500),
    actor INTEGER NOT NULL REFERENCES staff(staff_id),
    created_at REAL NOT NULL,
    UNIQUE(patient_id,kind,subject_key,version),
    CHECK ((kind='confirm' AND decision IN ('direct','self','family','staff','record')) OR
           (kind='review' AND decision='rechecked') OR
           (kind='resolve' AND decision IN ('different_time','different_scope','corrected','unresolved')) OR
           (kind='baseline' AND decision IN ('reported','selected','withdrawn'))),
    CHECK (kind='confirm' OR length(trim(reason))>0)
);
CREATE TRIGGER pharmacy_state_reviews_append_only_update BEFORE UPDATE ON pharmacy_state_reviews
BEGIN SELECT RAISE(ABORT,'append_only'); END;
CREATE TRIGGER pharmacy_state_reviews_append_only_delete BEFORE DELETE ON pharmacy_state_reviews
BEGIN SELECT RAISE(ABORT,'append_only'); END;
