-- 文書の確定版と、提供の記録（#1098・#1106）。どちらも追記だけで、直さない。
-- 訂正の理由は、訂正を始めてから次の版を確定するまで文書の行に持ち、確定のときにその版へ写す。
ALTER TABLE documents ADD COLUMN correction_reason TEXT NOT NULL DEFAULT ''
  CHECK (length(correction_reason) <= 200 AND (status = 'correcting') = (correction_reason <> ''));
-- 確定版。確定のたびに1行を足す。項目の値・見出しの表示名・様式の版・根拠の束縛と、それらの digest を持つ。
-- draft_version は確定した下書きの版で、同じ確定の再送を見分けるのに使う。2版目からは訂正の理由が要る。
CREATE TABLE document_versions (
  version_id INTEGER PRIMARY KEY,
  document_id INTEGER NOT NULL REFERENCES documents(document_id),
  confirmed_version INTEGER NOT NULL CHECK (confirmed_version >= 1),
  schema_version INTEGER NOT NULL CHECK (schema_version >= 1),
  values_json TEXT NOT NULL,
  header_json TEXT NOT NULL,
  binding_json TEXT,
  digest TEXT NOT NULL CHECK (length(digest) = 64),
  draft_version INTEGER NOT NULL CHECK (draft_version >= 1),
  reason TEXT NOT NULL DEFAULT '' CHECK (length(reason) <= 200),
  confirmed_by INTEGER NOT NULL REFERENCES staff(staff_id),
  confirmed_at REAL NOT NULL,
  UNIQUE (document_id, confirmed_version),
  CHECK ((confirmed_version = 1) = (reason = ''))
);
CREATE TRIGGER document_versions_append_only_update BEFORE UPDATE ON document_versions
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER document_versions_append_only_delete BEFORE DELETE ON document_versions
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
-- 確定版を提供先へ渡した事実の記録。誤りは打ち消しの行（reverses）で直し、打ち消しは1件につき1回に限る。
-- 方法の語彙はコードが持つ（表の CHECK で固定すると、語彙を足すたびに追記だけの表を作り直すことになる）。
CREATE TABLE document_provisions (
  provision_id INTEGER PRIMARY KEY,
  document_id INTEGER NOT NULL,
  confirmed_version INTEGER NOT NULL,
  method TEXT NOT NULL CHECK (length(method) BETWEEN 1 AND 20),
  provided_on TEXT NOT NULL CHECK (date(provided_on) IS provided_on),
  note TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 200),
  reverses INTEGER REFERENCES document_provisions(provision_id),
  actor INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL,
  FOREIGN KEY (document_id, confirmed_version) REFERENCES document_versions(document_id, confirmed_version)
);
CREATE INDEX document_provisions_document ON document_provisions(document_id, confirmed_version);
CREATE UNIQUE INDEX document_provisions_reverses ON document_provisions(reverses) WHERE reverses IS NOT NULL;
CREATE TRIGGER document_provisions_append_only_update BEFORE UPDATE ON document_provisions
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER document_provisions_append_only_delete BEFORE DELETE ON document_provisions
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
