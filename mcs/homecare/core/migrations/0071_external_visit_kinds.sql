-- 他の事業所の訪問の種類をモジュールの宣言で足せるよう、kind の固定値の検査だけを外す（#1179）。
-- 薬局の訪問の記録が external_id を参照しているので、外部キーの検査を commit まで遅らせ、
-- 空の表に置き換えてから行を戻す。行の入った表の改名では、参照の不足が解消されず commit で失敗する。
PRAGMA defer_foreign_keys=ON;
CREATE TABLE external_visits_old AS SELECT * FROM external_visits;
CREATE TABLE external_visits_new (
  external_id INTEGER PRIMARY KEY,
  patient_id INTEGER REFERENCES patients(patient_id),
  facility_id INTEGER REFERENCES facilities(facility_id),
  organization_id INTEGER REFERENCES organizations(organization_id),
  kind TEXT NOT NULL CHECK (kind <> ''),
  rule TEXT NOT NULL DEFAULT '' CHECK (rule IN ('', 'weekly', 'biweekly', 'monthly')),
  weekday INTEGER CHECK (weekday BETWEEN 0 AND 6),
  start_date TEXT NOT NULL,
  end_date TEXT NOT NULL DEFAULT '',
  start_time TEXT NOT NULL DEFAULT '',
  end_time TEXT NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 200),
  source TEXT NOT NULL DEFAULT 'manual' CHECK (source IN ('manual', 'candidate')),
  active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
  version INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL,
  CHECK ((patient_id IS NULL) != (facility_id IS NULL)),
  CHECK ((rule = '') = (weekday IS NULL))
);
DROP TABLE external_visits;
ALTER TABLE external_visits_new RENAME TO external_visits;
INSERT INTO external_visits(external_id,patient_id,facility_id,organization_id,kind,rule,weekday,start_date,end_date,
  start_time,end_time,note,source,active,version,created_at)
SELECT external_id,patient_id,facility_id,organization_id,kind,rule,weekday,start_date,end_date,
  start_time,end_time,note,source,active,version,created_at FROM external_visits_old;
DROP TABLE external_visits_old;
CREATE INDEX external_visits_patient ON external_visits(patient_id, start_date) WHERE patient_id IS NOT NULL;
CREATE INDEX external_visits_facility ON external_visits(facility_id, start_date) WHERE facility_id IS NOT NULL;
