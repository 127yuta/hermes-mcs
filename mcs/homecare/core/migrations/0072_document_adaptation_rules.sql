-- 承認した表し方を文書の生成に適用する規則（#1114）。範囲・文書の種別・key ごとに版を足すだけで、直さず消さない。
-- いちばん新しい版だけが効く。value_json が NULL の版は停止を表し、戻すときは前の値を持つ新しい版を足す（restores が戻した版）。
-- 値は型付きの設定の値だけで、文面・患者・氏名は入れない。
CREATE TABLE document_adaptation_rules (
  rule_id INTEGER PRIMARY KEY,
  scope TEXT NOT NULL CHECK (scope IN ('staff', 'qualification', 'office')),
  scope_value TEXT NOT NULL CHECK (length(scope_value) <= 127 AND (scope = 'office') = (scope_value = '')),
  document_kind TEXT NOT NULL CHECK (length(document_kind) BETWEEN 3 AND 127),
  setting_key TEXT NOT NULL CHECK (length(setting_key) BETWEEN 3 AND 127),
  rule_version INTEGER NOT NULL CHECK (rule_version >= 1),
  value_json TEXT CHECK (value_json IS NULL OR json_valid(value_json) AND length(value_json) <= 200),
  expires_at REAL,
  proposal_id INTEGER NOT NULL REFERENCES document_adaptation_proposals(proposal_id),
  restores INTEGER REFERENCES document_adaptation_rules(rule_id),
  decided_by INTEGER NOT NULL REFERENCES staff(staff_id),
  reason TEXT NOT NULL CHECK (length(reason) BETWEEN 1 AND 200),
  created_at REAL NOT NULL,
  UNIQUE (scope, scope_value, document_kind, setting_key, rule_version),
  CHECK ((value_json IS NULL) = (expires_at IS NULL)),
  CHECK (restores IS NULL OR value_json IS NOT NULL)
);
CREATE TRIGGER document_adaptation_rules_append_only_update BEFORE UPDATE ON document_adaptation_rules
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER document_adaptation_rules_append_only_delete BEFORE DELETE ON document_adaptation_rules
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
