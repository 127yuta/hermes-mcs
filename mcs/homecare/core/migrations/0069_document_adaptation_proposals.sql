-- 文書の表し方の改善候補（#1113）。承認しても、この表の状態が変わるだけで文書の作り方には効かない。
-- scope_value は staff なら職員の番号、qualification なら資格の符号、office なら空。value_json は型付きの設定の値だけを持つ。
-- 候補・根拠のどちらにも、文面・患者・氏名は入れない。expires_at を過ぎた候補は承認できず、見送りは同じ値を出さない期限になる。
CREATE TABLE document_adaptation_proposals (
  proposal_id INTEGER PRIMARY KEY,
  scope TEXT NOT NULL CHECK (scope IN ('staff', 'qualification', 'office')),
  scope_value TEXT NOT NULL CHECK (length(scope_value) <= 127 AND (scope = 'office') = (scope_value = '')),
  document_kind TEXT NOT NULL CHECK (length(document_kind) BETWEEN 3 AND 127),
  setting_key TEXT NOT NULL CHECK (length(setting_key) BETWEEN 3 AND 127),
  value_json TEXT NOT NULL CHECK (json_valid(value_json) AND length(value_json) <= 200),
  evidence_count INTEGER NOT NULL CHECK (evidence_count >= patient_count),
  patient_count INTEGER NOT NULL CHECK (patient_count >= 1),
  status TEXT NOT NULL DEFAULT 'proposed' CHECK (status IN ('proposed', 'approved', 'dismissed', 'expired')),
  expires_at REAL NOT NULL,
  created_by INTEGER NOT NULL REFERENCES staff(staff_id),
  decided_by INTEGER REFERENCES staff(staff_id),
  decided_at REAL,
  version INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  CHECK ((status IN ('approved', 'dismissed')) = (decided_by IS NOT NULL)),
  CHECK ((decided_by IS NULL) = (decided_at IS NULL))
);
-- 決まっていない同じ候補は1件だけにする。期限が切れた後は、新しい根拠で別の行として出し直せる。
CREATE UNIQUE INDEX document_adaptation_proposals_open
  ON document_adaptation_proposals(scope, scope_value, document_kind, setting_key, value_json) WHERE status = 'proposed';
-- 候補の根拠にした修正の記録の番号だけ。
CREATE TABLE document_adaptation_evidence (
  proposal_id INTEGER NOT NULL REFERENCES document_adaptation_proposals(proposal_id),
  feedback_id INTEGER NOT NULL REFERENCES document_feedback(feedback_id),
  PRIMARY KEY (proposal_id, feedback_id)
);
