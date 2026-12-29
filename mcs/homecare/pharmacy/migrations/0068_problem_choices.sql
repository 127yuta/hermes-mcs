-- 採否は課題と根拠の版・対象回・範囲ごと。原文や抽出本文は保存せず、採用先は通常の課題リンク。
CREATE TABLE pharmacy_problem_choices (
    choice_id INTEGER PRIMARY KEY,
    patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
    problem_id INTEGER NOT NULL REFERENCES pharmacy_problems(problem_id),
    problem_version INTEGER NOT NULL CHECK(problem_version>0),
    candidate_key TEXT NOT NULL CHECK(length(candidate_key)=64),
    kind TEXT NOT NULL CHECK(kind IN ('visit','record','prescription','inquiry','carryover','post')),
    source_id INTEGER NOT NULL CHECK(source_id>0),
    source_version TEXT NOT NULL CHECK(length(source_version)>0),
    row_key INTEGER NOT NULL CHECK(row_key>=0),
    fact_key TEXT NOT NULL,
    scope_version INTEGER NOT NULL CHECK(scope_version>=0),
    decision TEXT NOT NULL CHECK(decision IN ('adopt','separate','hold')),
    link_id INTEGER REFERENCES pharmacy_problem_links(link_id),
    actor INTEGER NOT NULL REFERENCES staff(staff_id),
    created_at REAL NOT NULL,
    version INTEGER NOT NULL CHECK(version>0),
    UNIQUE(problem_id,candidate_key,version),
    CHECK((link_id IS NOT NULL)=(decision='adopt'))
);
CREATE INDEX pharmacy_problem_choices_patient ON pharmacy_problem_choices(patient_id,problem_id);
CREATE INDEX pharmacy_problem_choices_link ON pharmacy_problem_choices(link_id);
CREATE TRIGGER pharmacy_problem_choices_append_only_update BEFORE UPDATE ON pharmacy_problem_choices
BEGIN SELECT RAISE(ABORT,'append_only'); END;
CREATE TRIGGER pharmacy_problem_choices_append_only_delete BEFORE DELETE ON pharmacy_problem_choices
BEGIN SELECT RAISE(ABORT,'append_only'); END;
