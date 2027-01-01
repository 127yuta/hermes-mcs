-- 職員の勤務の表（#656）: 職員×日の割当を、直した日だけ行として持つ。既定は稼働曜日から読むときに導き、
-- 行として埋めない。種類は符号で持ち、名前を変えたり使わなくしたりしても過去の表は変わらない。
CREATE TABLE shift_kinds (
  code TEXT PRIMARY KEY CHECK (code GLOB '[a-z][a-z0-9_]*' AND length(code) <= 30),
  label TEXT NOT NULL CHECK (length(label) BETWEEN 1 AND 40),
  start_time TEXT NOT NULL DEFAULT '' CHECK (start_time = '' OR start_time GLOB '[0-2][0-9]:[0-5][0-9]'),
  end_time TEXT NOT NULL DEFAULT '' CHECK (end_time = '' OR end_time GLOB '[0-2][0-9]:[0-5][0-9]'),
  on_visit INTEGER NOT NULL DEFAULT 1 CHECK (on_visit IN (0, 1)),
  sort INTEGER NOT NULL DEFAULT 1 CHECK (sort BETWEEN 1 AND 99),
  version INTEGER NOT NULL DEFAULT 1,
  created_by INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  ended_at REAL,
  ended_by INTEGER REFERENCES staff(staff_id),
  CHECK ((ended_at IS NULL) = (ended_by IS NULL)),
  CHECK ((start_time = '') = (end_time = ''))
);
CREATE TABLE staff_shifts (
  staff_id INTEGER NOT NULL REFERENCES staff(staff_id),
  shift_date TEXT NOT NULL CHECK (shift_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
  kind TEXT NOT NULL REFERENCES shift_kinds(code),
  note TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 200),
  version INTEGER NOT NULL DEFAULT 1,
  created_by INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  PRIMARY KEY (staff_id, shift_date)
);
CREATE INDEX staff_shifts_day ON staff_shifts(shift_date, staff_id);
