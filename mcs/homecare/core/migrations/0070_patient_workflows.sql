-- 利用者ごとの工程の今の状態と期限（#1190）。工程・状態の符号と遷移表は職種モジュールの宣言（Module.workflows）が持つ。
-- period は月ごとの工程の月（YYYY-MM）で、それ以外は空。round は同じ工程の何回目かで、終わった工程をもう一度始めると1つ増える。
-- due_on は今の状態に入ったときに決めた期限。due_unconfirmed は、休業日・祝日の登録が未確認の年を数えて決めたことを表す。
CREATE TABLE patient_workflows (
  workflow_id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  kind TEXT NOT NULL CHECK (length(kind) BETWEEN 3 AND 127),
  period TEXT NOT NULL DEFAULT '' CHECK (length(period) IN (0, 7)),
  round INTEGER NOT NULL DEFAULT 1 CHECK (round >= 1),
  state TEXT NOT NULL CHECK (length(state) BETWEEN 1 AND 32),
  due_on TEXT CHECK (length(due_on) = 10),
  due_unconfirmed INTEGER NOT NULL DEFAULT 0 CHECK (due_unconfirmed IN (0, 1)),
  version INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  UNIQUE (patient_id, kind, period, round),
  CHECK (due_on IS NOT NULL OR due_unconfirmed = 0)
);
CREATE INDEX patient_workflows_due ON patient_workflows(due_on) WHERE due_on IS NOT NULL;
-- 状態を変えた記録。始めた行は from_state が NULL。1行ずつ足すだけで、直さない。
CREATE TABLE patient_workflow_events (
  event_id INTEGER PRIMARY KEY,
  workflow_id INTEGER NOT NULL REFERENCES patient_workflows(workflow_id),
  from_state TEXT,
  to_state TEXT NOT NULL,
  reason TEXT NOT NULL DEFAULT '' CHECK (length(reason) <= 200),
  actor INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL
);
CREATE INDEX patient_workflow_events_workflow ON patient_workflow_events(workflow_id);
CREATE TRIGGER patient_workflow_events_append_only_update BEFORE UPDATE ON patient_workflow_events
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER patient_workflow_events_append_only_delete BEFORE DELETE ON patient_workflow_events
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
