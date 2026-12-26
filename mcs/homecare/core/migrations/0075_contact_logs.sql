-- 連絡した事実の記録（#655）。行は足すだけで、誤りは打ち消しの行で直す。用件・相手・結果の符号は
-- homecare_contacts が確かめる。ここでは形だけを決め、符号を足すたびに表を作り直さずに済むようにする。
-- settles_id は、元のお知らせが台帳の変更で消えて用件が終わったときの、用件の最後の連絡。
-- thread_id は同じ用件の最初の行。相手の名前は記録した時点の表示名で、台帳の名前が変わっても変えない。
CREATE TABLE contact_logs (
  contact_id INTEGER PRIMARY KEY,
  thread_id INTEGER NOT NULL REFERENCES contact_logs(contact_id),
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  visit_id INTEGER REFERENCES visits(visit_id),
  purpose TEXT NOT NULL CHECK (length(purpose) BETWEEN 1 AND 60),
  recipient_kind TEXT NOT NULL CHECK (length(recipient_kind) BETWEEN 1 AND 20),
  recipient_id INTEGER NOT NULL,
  recipient_name TEXT NOT NULL CHECK (length(recipient_name) BETWEEN 1 AND 300),
  channel TEXT NOT NULL CHECK (length(channel) BETWEEN 1 AND 20),
  direction TEXT NOT NULL CHECK (direction IN ('out', 'in', 'missed')),
  result TEXT NOT NULL CHECK (length(result) BETWEEN 1 AND 20),
  decision TEXT NOT NULL DEFAULT '' CHECK (length(decision) <= 20),
  contacted_at TEXT NOT NULL CHECK (length(contacted_at) = 16),
  next_staff_id INTEGER REFERENCES staff(staff_id),
  due_date TEXT NOT NULL DEFAULT '',
  due_time TEXT NOT NULL DEFAULT '' CHECK (due_time = '' OR due_date <> ''),
  notice_key TEXT NOT NULL DEFAULT '' CHECK (length(notice_key) <= 200),
  inquiry_id INTEGER,
  memo TEXT NOT NULL DEFAULT '' CHECK (length(memo) <= 200),
  reverses_id INTEGER UNIQUE REFERENCES contact_logs(contact_id),
  settles_id INTEGER UNIQUE REFERENCES contact_logs(contact_id),
  actor INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL,
  CHECK (thread_id <= contact_id),
  CHECK (reverses_id IS NULL OR reverses_id < contact_id),
  CHECK (settles_id IS NULL OR settles_id < contact_id),
  CHECK (reverses_id IS NULL OR settles_id IS NULL)
);
CREATE INDEX contact_logs_patient ON contact_logs(patient_id, contact_id);
CREATE INDEX contact_logs_thread ON contact_logs(thread_id, contact_id);
CREATE TRIGGER contact_logs_append_only_update BEFORE UPDATE ON contact_logs
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER contact_logs_append_only_delete BEFORE DELETE ON contact_logs
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
