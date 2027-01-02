-- 予定の知らせの下書きと承認の受付（#674/#677/#942 の配線）。実送信は別の処理。
CREATE TABLE notice_drafts (
  draft_id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  day TEXT NOT NULL,
  project_id INTEGER,
  time_before TEXT,
  time_after TEXT,
  body TEXT NOT NULL,
  schedule_version INTEGER NOT NULL,
  state TEXT NOT NULL DEFAULT 'unsent' CHECK (state IN ('unsent','hand_edited','approved','sent','unknown','cancelled','obsolete')),
  hand_edited INTEGER NOT NULL DEFAULT 0,
  approval_hash TEXT,
  receipt_id TEXT,
  result TEXT,
  result_note TEXT,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  version INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX notice_drafts_patient_day ON notice_drafts(patient_id, day, state);
CREATE INDEX notice_drafts_state ON notice_drafts(state);

CREATE TABLE notice_receipts (
  receipt_id TEXT PRIMARY KEY,
  draft_id INTEGER NOT NULL REFERENCES notice_drafts(draft_id),
  approval_hash TEXT NOT NULL,
  approver TEXT NOT NULL,
  reason TEXT NOT NULL,
  approved_at REAL NOT NULL,
  expires_at REAL,
  state TEXT NOT NULL DEFAULT 'accepted' CHECK (state IN ('accepted','sent','unknown','rejected','stale','cancelled')),
  created_at REAL NOT NULL
);
CREATE INDEX notice_receipts_approval ON notice_receipts(approval_hash);
