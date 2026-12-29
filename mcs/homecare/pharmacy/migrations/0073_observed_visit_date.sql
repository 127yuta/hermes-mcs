-- 観察時点の訪問日を残す。訪問を訂正した後の予定日で古い観察を補わない。
ALTER TABLE pharmacy_home_observations ADD COLUMN recorded_visit_date TEXT
    CHECK(recorded_visit_date IS NULL OR date(recorded_visit_date) IS recorded_visit_date);
DROP TRIGGER pharmacy_home_observations_no_update;
UPDATE pharmacy_home_observations AS o
SET recorded_visit_date=v.visit_date
FROM visits AS v
WHERE v.patient_id=o.patient_id AND v.visit_id=o.visit_id AND v.version=o.visit_version
    AND date(v.visit_date) IS v.visit_date;
CREATE TRIGGER pharmacy_home_observations_no_update BEFORE UPDATE ON pharmacy_home_observations
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
