-- 人が書いて承認した返信の下書きと受付（#1194 の配線）。実送信は別の処理。
CREATE TABLE reply_drafts (
  reply_id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  project_id INTEGER NOT NULL,
  parent_post TEXT NOT NULL,
  parent_version INTEGER NOT NULL,
  body TEXT NOT NULL,
  body_version INTEGER NOT NULL DEFAULT 1,
  state TEXT NOT NULL DEFAULT 'draft' CHECK (state IN ('draft','approved','sent','unknown','cancelled')),
  approval_hash TEXT,
  receipt_id TEXT,
  result TEXT,
  result_note TEXT,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  version INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX reply_drafts_patient ON reply_drafts(patient_id, state);

CREATE TABLE reply_receipts (
  receipt_id TEXT PRIMARY KEY,
  reply_id INTEGER NOT NULL REFERENCES reply_drafts(reply_id),
  approval_hash TEXT NOT NULL,
  approver TEXT NOT NULL,
  reason TEXT NOT NULL,
  approved_at REAL NOT NULL,
  state TEXT NOT NULL DEFAULT 'accepted' CHECK (state IN ('accepted','sent','unknown','rejected','stale','cancelled')),
  created_at REAL NOT NULL
);
CREATE INDEX reply_receipts_approval ON reply_receipts(approval_hash);
