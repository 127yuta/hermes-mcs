-- 職種横断の文書の下書きと、生成の束縛（#1098・#1104）。
-- 下書きは人が保存した値と規則で起こした値を持ち、訪問をまたいで残る。確定版は別の表に追記する（その表は確定の経路 #1106 で足す）。
-- 訪問か期間のある文書は、用途（種別・患者・訪問・期間・提供先とその関係）ごとに1件。訂正は同じ文書の新しい版になる。
CREATE TABLE documents (
  document_id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  kind TEXT NOT NULL CHECK (length(kind) BETWEEN 3 AND 127),
  schema_version INTEGER NOT NULL CHECK (schema_version >= 1),
  visit_id INTEGER REFERENCES visits(visit_id),
  period_start TEXT,
  period_end TEXT,
  recipient_organization_id INTEGER REFERENCES organizations(organization_id),
  recipient_contact_id INTEGER REFERENCES organization_contacts(contact_id),
  recipient_relation TEXT NOT NULL DEFAULT '' CHECK (length(recipient_relation) <= 40),
  status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'confirmed', 'correcting', 'discarded')),
  draft_json TEXT,
  binding_json TEXT,
  confirmed_version INTEGER NOT NULL DEFAULT 0 CHECK (confirmed_version >= 0),
  created_by INTEGER NOT NULL REFERENCES staff(staff_id),
  version INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  CHECK ((period_start IS NULL) = (period_end IS NULL)),
  CHECK (period_start IS NULL OR (length(period_start) = 10 AND length(period_end) = 10 AND period_start <= period_end)),
  CHECK (recipient_organization_id IS NOT NULL OR recipient_contact_id IS NULL),
  CHECK ((recipient_organization_id IS NULL) = (recipient_relation = '')),
  CHECK (status NOT IN ('draft', 'correcting') OR draft_json IS NOT NULL),
  CHECK (status <> 'confirmed' OR draft_json IS NULL),
  CHECK ((status IN ('confirmed', 'correcting')) = (confirmed_version > 0))
);
CREATE UNIQUE INDEX documents_bound_subject ON documents(
  kind, patient_id, COALESCE(visit_id, 0), COALESCE(period_start, ''), COALESCE(period_end, ''),
  COALESCE(recipient_organization_id, 0), COALESCE(recipient_contact_id, 0), recipient_relation)
  WHERE status <> 'discarded' AND (visit_id IS NOT NULL OR period_start IS NOT NULL);
CREATE UNIQUE INDEX documents_draft_subject ON documents(
  kind, patient_id, COALESCE(recipient_organization_id, 0), COALESCE(recipient_contact_id, 0), recipient_relation)
  WHERE status = 'draft' AND visit_id IS NULL AND period_start IS NULL;
CREATE INDEX documents_patient ON documents(patient_id, kind, created_at);
-- 生成1回ぶんの束縛。読んだ根拠の原本IDと版だけを持ち、文面は持たない。同じ文書で動く生成は1つ。
CREATE TABLE document_sessions (
  session_id TEXT PRIMARY KEY CHECK (length(session_id) = 32),
  document_id INTEGER NOT NULL REFERENCES documents(document_id),
  actor_staff_id INTEGER NOT NULL REFERENCES staff(staff_id),
  state TEXT NOT NULL CHECK (state IN ('running', 'closed', 'cancelled', 'failed', 'stale')),
  binding_json TEXT NOT NULL,
  opened_at REAL NOT NULL,
  expires_at REAL NOT NULL,
  ended_at REAL
);
CREATE UNIQUE INDEX document_sessions_running ON document_sessions(document_id) WHERE state = 'running';
CREATE INDEX document_sessions_opened ON document_sessions(opened_at);
