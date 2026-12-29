-- 介入の実施者と対象使用回は薬剤師が明示する。入力者や過去の提案から補完しない。
CREATE TABLE pharmacy_intervention_rounds (
    round_id INTEGER PRIMARY KEY,
    patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
    inquiry_id INTEGER NOT NULL REFERENCES pharmacy_inquiries(inquiry_id),
    inquiry_version INTEGER NOT NULL CHECK(inquiry_version>0),
    history_version INTEGER NOT NULL CHECK(history_version>=0),
    supersedes INTEGER UNIQUE REFERENCES pharmacy_intervention_rounds(round_id),
    version INTEGER NOT NULL CHECK(version>0),
    effective_on TEXT NOT NULL CHECK(length(effective_on)=10),
    implemented_on TEXT NOT NULL CHECK(length(implemented_on) IN (0,10)),
    state TEXT NOT NULL CHECK(state IN ('done','partial','unused','proposal','cancelled')),
    performers TEXT NOT NULL CHECK(json_array_length(performers)>0),
    use_ids TEXT NOT NULL CHECK(json_valid(use_ids)),
    excluded_assessments TEXT NOT NULL CHECK(json_valid(excluded_assessments)),
    purpose TEXT NOT NULL CHECK(length(trim(purpose)) BETWEEN 1 AND 300),
    review_on TEXT NOT NULL CHECK(length(review_on) IN (0,10)),
    closed_on TEXT NOT NULL CHECK(length(closed_on) IN (0,10)),
    closure TEXT NOT NULL CHECK(closure IN ('','hospital','transfer','finished','other')),
    reason TEXT NOT NULL CHECK(length(reason)<=300),
    actor INTEGER NOT NULL REFERENCES staff(staff_id),
    created_at REAL NOT NULL,
    CHECK((closed_on='')=(closure='')),
    CHECK((supersedes IS NULL)=(version=1))
);
CREATE INDEX pharmacy_intervention_rounds_patient ON pharmacy_intervention_rounds(patient_id,inquiry_id,round_id);
CREATE INDEX pharmacy_intervention_rounds_day ON pharmacy_intervention_rounds(effective_on,implemented_on);
CREATE TRIGGER pharmacy_intervention_rounds_append_only_update BEFORE UPDATE ON pharmacy_intervention_rounds
BEGIN SELECT RAISE(ABORT,'append_only'); END;
CREATE TRIGGER pharmacy_intervention_rounds_append_only_delete BEFORE DELETE ON pharmacy_intervention_rounds
BEGIN SELECT RAISE(ABORT,'append_only'); END;
