-- 希望は聞き取りの出所を参照する。本人同意や計画の採択とは独立した履歴。
CREATE TABLE pharmacy_wishes (
    wish_id INTEGER PRIMARY KEY,
    patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
    version INTEGER NOT NULL CHECK(version>=1),
    supersedes INTEGER UNIQUE REFERENCES pharmacy_wishes(wish_id),
    fact_id INTEGER REFERENCES pharmacy_hearing_facts(fact_id),
    fact_version INTEGER CHECK(fact_version>0),
    subject TEXT NOT NULL CHECK(subject IN ('patient','family')),
    subject_name TEXT NOT NULL CHECK(length(subject_name)<=80),
    response TEXT NOT NULL CHECK(response IN ('stated','deferred','unspecified','unasked','withdrawn')),
    summary TEXT NOT NULL CHECK(length(summary)<=500),
    sharing TEXT NOT NULL CHECK(sharing IN ('unknown','internal','selected')),
    purposes TEXT NOT NULL CHECK(json_valid(purposes) AND json_type(purposes)='array'),
    reason TEXT NOT NULL CHECK(length(reason)<=200),
    actor INTEGER NOT NULL REFERENCES staff(staff_id),
    created_at REAL NOT NULL,
    CHECK((fact_id IS NULL)=(fact_version IS NULL)),
    CHECK(fact_id IS NOT NULL OR response IN ('unasked','withdrawn')),
    CHECK((supersedes IS NULL)=(version=1)),
    CHECK((supersedes IS NULL)=(reason=''))
);
CREATE INDEX pharmacy_wishes_patient ON pharmacy_wishes(patient_id,wish_id);
CREATE INDEX pharmacy_wishes_fact ON pharmacy_wishes(patient_id,fact_id,wish_id);
CREATE TRIGGER pharmacy_wishes_append_only_update BEFORE UPDATE ON pharmacy_wishes
BEGIN SELECT RAISE(ABORT,'append_only'); END;
CREATE TRIGGER pharmacy_wishes_append_only_delete BEFORE DELETE ON pharmacy_wishes
BEGIN SELECT RAISE(ABORT,'append_only'); END;
