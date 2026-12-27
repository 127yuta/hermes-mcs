-- 確定計画の内容と出力履歴には書き戻さない。各版の目標と本人・家族・薬剤師の評価を独立して残す。
CREATE TABLE pharmacy_wish_goals (
    goal_id INTEGER PRIMARY KEY,
    patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
    wish_id INTEGER NOT NULL REFERENCES pharmacy_wishes(wish_id),
    wish_version INTEGER NOT NULL CHECK(wish_version>0),
    problem_id INTEGER NOT NULL REFERENCES pharmacy_problems(problem_id),
    problem_version INTEGER NOT NULL CHECK(problem_version>0),
    revision_id INTEGER NOT NULL REFERENCES pharmacy_care_plan_revisions(revision_id),
    plan_version INTEGER NOT NULL CHECK(plan_version>0),
    use_id INTEGER REFERENCES pharmacy_intervention_outcomes(outcome_id),
    use_version INTEGER CHECK(use_version>0),
    goal TEXT NOT NULL CHECK(length(trim(goal)) BETWEEN 1 AND 300),
    review_on TEXT NOT NULL,
    supersedes INTEGER UNIQUE REFERENCES pharmacy_wish_goals(goal_id),
    version INTEGER NOT NULL CHECK(version>=1),
    reason TEXT NOT NULL CHECK(length(reason)<=200),
    withdrawn INTEGER NOT NULL CHECK(withdrawn IN (0,1)),
    actor INTEGER NOT NULL REFERENCES staff(staff_id),
    created_at REAL NOT NULL,
    CHECK ((use_id IS NULL)=(use_version IS NULL)),
    CHECK ((supersedes IS NULL)=(version=1)),
    CHECK ((supersedes IS NULL)=(reason=''))
);
CREATE INDEX pharmacy_wish_goals_patient ON pharmacy_wish_goals(patient_id,goal_id);
CREATE INDEX pharmacy_wish_goals_use ON pharmacy_wish_goals(use_id);
CREATE TRIGGER pharmacy_wish_goals_append_only_update BEFORE UPDATE ON pharmacy_wish_goals
BEGIN SELECT RAISE(ABORT,'append_only'); END;
CREATE TRIGGER pharmacy_wish_goals_append_only_delete BEFORE DELETE ON pharmacy_wish_goals
BEGIN SELECT RAISE(ABORT,'append_only'); END;

CREATE TABLE pharmacy_goal_reports (
    report_id INTEGER PRIMARY KEY,
    patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
    goal_id INTEGER NOT NULL REFERENCES pharmacy_wish_goals(goal_id),
    respondent TEXT NOT NULL CHECK(respondent IN ('patient','family','pharmacist')),
    respondent_name TEXT NOT NULL CHECK(length(respondent_name)<=80),
    observed_on TEXT NOT NULL,
    words TEXT NOT NULL CHECK(length(trim(words)) BETWEEN 1 AND 500),
    actor INTEGER NOT NULL REFERENCES staff(staff_id),
    created_at REAL NOT NULL,
    version INTEGER NOT NULL CHECK(version>0),
    UNIQUE(goal_id,version)
);
CREATE INDEX pharmacy_goal_reports_patient ON pharmacy_goal_reports(patient_id,goal_id);
CREATE TRIGGER pharmacy_goal_reports_append_only_update BEFORE UPDATE ON pharmacy_goal_reports
BEGIN SELECT RAISE(ABORT,'append_only'); END;
CREATE TRIGGER pharmacy_goal_reports_append_only_delete BEFORE DELETE ON pharmacy_goal_reports
BEGIN SELECT RAISE(ABORT,'append_only'); END;
