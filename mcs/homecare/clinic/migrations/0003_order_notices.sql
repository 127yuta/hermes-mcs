-- 指示書の版を誰に何を伝えたか、宛先別の確認と回答（#2014）。伝えた版・受領の確認・回答は別の事実で、
-- 既読やスタンプだけでは完了しない。再発行では版が進んだ宛先だけが再確認に戻る。
CREATE TABLE clinic_order_notices (
  notice_id INTEGER PRIMARY KEY,
  series_id INTEGER NOT NULL,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  version_no INTEGER NOT NULL CHECK (version_no > 0),
  organization_id INTEGER NOT NULL REFERENCES organizations(organization_id),
  contact_id INTEGER,
  matter TEXT NOT NULL CHECK (length(trim(matter)) BETWEEN 1 AND 200),
  deadline TEXT NOT NULL DEFAULT '' CHECK (deadline = '' OR deadline GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
  answer_needed INTEGER NOT NULL DEFAULT 0 CHECK (answer_needed IN (0,1)),
  told_on TEXT NOT NULL DEFAULT '' CHECK (told_on = '' OR told_on GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
  confirmed_on TEXT NOT NULL DEFAULT '' CHECK (confirmed_on = '' OR confirmed_on GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
  answered_on TEXT NOT NULL DEFAULT '' CHECK (answered_on = '' OR answered_on GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
  withdrawn_reason TEXT NOT NULL DEFAULT '' CHECK (length(withdrawn_reason) <= 200),
  held INTEGER NOT NULL DEFAULT 0 CHECK (held IN (0,1)),
  assignee_id INTEGER REFERENCES staff(staff_id),
  communication_id INTEGER REFERENCES communications(communication_id),
  version INTEGER NOT NULL DEFAULT 1,
  created_by INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX clinic_order_notices_series ON clinic_order_notices(series_id, version_no);
CREATE INDEX clinic_order_notices_patient ON clinic_order_notices(patient_id, notice_id);
