-- MCS の投稿からの候補（#652）。候補は台帳の変更ではなく、採用・取下げは人が決める。
CREATE TABLE pharmacy_post_candidates (
  candidate_id INTEGER PRIMARY KEY,
  post_id TEXT,
  patient_id INTEGER REFERENCES patients(patient_id),
  kind TEXT NOT NULL CHECK (kind IN ('extra_prescription', 'change_notice', 'residual_report', 'visit_time_request')),
  quote TEXT NOT NULL DEFAULT '' CHECK (length(quote) <= 200),
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'adopted', 'dismissed')),
  at REAL NOT NULL,
  actor INTEGER NOT NULL REFERENCES staff(staff_id),
  decided_at REAL,
  decided_by INTEGER REFERENCES staff(staff_id)
);
CREATE INDEX pharmacy_post_candidates_open ON pharmacy_post_candidates(status, patient_id);
