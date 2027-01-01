-- 施設の申し送り票の版と行（#572）。票・版・行は追記だけ。印刷・配付・施設の確認は別の事実で、
-- 印刷しても配付済み・確認済みにはならない。訂正は変わった行だけ新しい版で出し直す。
CREATE TABLE sheet_issues (
  sheet_issue_id INTEGER PRIMARY KEY,
  facility_id INTEGER NOT NULL REFERENCES facilities(facility_id),
  on_date TEXT NOT NULL CHECK (date(on_date) IS on_date),
  at REAL NOT NULL,
  staff_id INTEGER NOT NULL REFERENCES staff(staff_id)
);
CREATE TABLE sheet_lines (
  sheet_line_id INTEGER PRIMARY KEY,
  sheet_issue_id INTEGER NOT NULL REFERENCES sheet_issues(sheet_issue_id),
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  change_key TEXT NOT NULL,
  content TEXT NOT NULL,
  version INTEGER NOT NULL CHECK (version >= 1),
  applied_on TEXT NOT NULL DEFAULT ''
);
CREATE INDEX sheet_lines_issue ON sheet_lines(sheet_issue_id);
CREATE INDEX sheet_lines_patient ON sheet_lines(patient_id, change_key, version);
-- 行ごとの確認。再発行で版が上がった行は、古い版の確認では足りない。
CREATE TABLE sheet_line_confirmations (
  confirmation_id INTEGER PRIMARY KEY,
  sheet_line_id INTEGER NOT NULL REFERENCES sheet_lines(sheet_line_id),
  at REAL NOT NULL,
  staff_id INTEGER NOT NULL REFERENCES staff(staff_id)
);
CREATE INDEX sheet_line_confirmations_line ON sheet_line_confirmations(sheet_line_id);
CREATE TRIGGER sheet_issues_no_update BEFORE UPDATE ON sheet_issues
BEGIN SELECT RAISE(ABORT, 'sheet_issues is append-only'); END;
CREATE TRIGGER sheet_issues_no_delete BEFORE DELETE ON sheet_issues
BEGIN SELECT RAISE(ABORT, 'sheet_issues is append-only'); END;
CREATE TRIGGER sheet_lines_no_update BEFORE UPDATE ON sheet_lines
BEGIN SELECT RAISE(ABORT, 'sheet_lines is append-only'); END;
CREATE TRIGGER sheet_lines_no_delete BEFORE DELETE ON sheet_lines
BEGIN SELECT RAISE(ABORT, 'sheet_lines is append-only'); END;
CREATE TRIGGER sheet_line_confirmations_no_update BEFORE UPDATE ON sheet_line_confirmations
BEGIN SELECT RAISE(ABORT, 'sheet_line_confirmations is append-only'); END;
CREATE TRIGGER sheet_line_confirmations_no_delete BEFORE DELETE ON sheet_line_confirmations
BEGIN SELECT RAISE(ABORT, 'sheet_line_confirmations is append-only'); END;
