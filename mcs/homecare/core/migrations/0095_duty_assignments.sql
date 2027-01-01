-- 夜間・休日などの当番（#695）: 勤務の表とは別に、誰がいつ時間外の連絡を受けるかを日時の範囲で持つ。
-- 種類は符号で持ち、名前を変えても過去の行は変わらない。終了した行は二度と解決しない。
CREATE TABLE duty_kinds (
  code TEXT PRIMARY KEY CHECK (code GLOB '[a-z][a-z0-9_]*' AND length(code) <= 30),
  label TEXT NOT NULL CHECK (length(label) BETWEEN 1 AND 40),
  start_time TEXT NOT NULL CHECK (start_time GLOB '[0-2][0-9]:[0-5][0-9]'),
  end_time TEXT NOT NULL CHECK (end_time GLOB '[0-2][0-9]:[0-5][0-9]' AND end_time <> start_time),
  sort INTEGER NOT NULL DEFAULT 1 CHECK (sort BETWEEN 1 AND 99),
  version INTEGER NOT NULL DEFAULT 1,
  created_by INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  ended_at REAL,
  ended_by INTEGER REFERENCES staff(staff_id),
  CHECK ((ended_at IS NULL) = (ended_by IS NULL))
);
CREATE TABLE duty_assignments (
  duty_id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL REFERENCES duty_kinds(code),
  staff_id INTEGER NOT NULL REFERENCES staff(staff_id),
  seq INTEGER NOT NULL CHECK (seq BETWEEN 1 AND 9),
  start_at TEXT NOT NULL CHECK (start_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-2][0-9]:[0-5][0-9]'),
  end_at TEXT NOT NULL CHECK (end_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-2][0-9]:[0-5][0-9]'),
  note TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 200),
  version INTEGER NOT NULL DEFAULT 1,
  created_by INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  ended_at REAL,
  ended_by INTEGER REFERENCES staff(staff_id),
  CHECK ((ended_at IS NULL) = (ended_by IS NULL)),
  CHECK (end_at > start_at)
);
CREATE INDEX duty_assignments_span ON duty_assignments(start_at, end_at) WHERE ended_at IS NULL;
CREATE INDEX duty_assignments_staff ON duty_assignments(staff_id, start_at) WHERE ended_at IS NULL;
-- 本人どうしの交代の申し出（#695）: 管理者の承認で記録に移る。決まった申し出は取り消せない。
CREATE TABLE duty_swaps (
  swap_id INTEGER PRIMARY KEY,
  duty_id INTEGER NOT NULL REFERENCES duty_assignments(duty_id),
  proposer_id INTEGER NOT NULL REFERENCES staff(staff_id),
  replacement_id INTEGER NOT NULL REFERENCES staff(staff_id),
  state TEXT NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'approved', 'refused')),
  note TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 200),
  version INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  decided_by INTEGER REFERENCES staff(staff_id),
  decided_at REAL,
  CHECK ((decided_at IS NULL) = (decided_by IS NULL)),
  CHECK ((state = 'pending') = (decided_at IS NULL))
);
CREATE INDEX duty_swaps_pending ON duty_swaps(state, duty_id);
