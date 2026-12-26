-- 患者の保険の別（医療・介護）を、期間つきで core の患者の属性として持つ（#1186）。期間は重ならない。
-- 列・検査・索引は、薬局の 0008・0009 と同じにする。行は薬局の coverages_to_core が番号と版を保って写す。
CREATE TABLE patient_coverages (
    coverage_id INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
    kind TEXT NOT NULL CHECK (kind IN ('medical', 'care')),
    care_level TEXT NOT NULL DEFAULT '' CHECK (care_level IN ('', '要支援1', '要支援2', '要介護1', '要介護2', '要介護3', '要介護4', '要介護5')),
    started_on TEXT NOT NULL,
    ended_on TEXT NOT NULL DEFAULT '',
    cert_valid_until TEXT NOT NULL DEFAULT '',
    confirmed_on TEXT NOT NULL,
    confirmed_method TEXT NOT NULL CHECK (confirmed_method IN ('card', 'online', 'hearing', 'facility', 'other')),
    note TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 200),
    version INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX patient_coverages_patient ON patient_coverages(patient_id, started_on);
-- 続いている期間は患者ごとに1つだけ。
CREATE UNIQUE INDEX patient_coverages_open ON patient_coverages(patient_id) WHERE ended_on='';
