-- 事業所の暦（#1178）。1日に1行で、消した日も行を残す。版が戻らないので、古い画面からの上書きを版で拒める。
-- closed は休業日、holiday は祝日、open は土日でも営業する日。人が登録し、外部からは取得しない。
CREATE TABLE office_calendar (
  entry_id INTEGER PRIMARY KEY,
  day TEXT NOT NULL UNIQUE CHECK (length(day) = 10),
  kind TEXT NOT NULL CHECK (kind IN ('closed', 'holiday', 'open')),
  name TEXT NOT NULL DEFAULT '' CHECK (length(name) <= 40),
  removed_at REAL,
  version INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
-- その年の登録を人が確認した印。行がないか confirmed が 0 の年は、祝日が0件なのか未登録なのか分からない年として扱う。
CREATE TABLE office_calendar_years (
  year INTEGER PRIMARY KEY CHECK (year BETWEEN 1 AND 9999),
  confirmed INTEGER NOT NULL CHECK (confirmed IN (0, 1)),
  version INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
