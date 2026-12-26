-- 他の事業所から受け取った文書の写しの受領（#1181）。いつ・誰から・どの版を受け取ったかを1行ずつ足すだけで、直さない。
-- 種類の符号は職種モジュールの宣言（Module.received_kinds）が持つ。organization_name は受け取った時点の名前で、
-- 事業所を改名しても変えない。document_version は相手が付けた版の表記で、台帳の版ではない。
-- 誤りは打ち消しの行（reverses）で直し、打ち消しは1件につき1回に限る。
CREATE TABLE received_documents (
  receipt_id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  kind TEXT NOT NULL CHECK (length(kind) BETWEEN 3 AND 127),
  received_on TEXT NOT NULL CHECK (date(received_on) IS received_on),
  organization_id INTEGER NOT NULL REFERENCES organizations(organization_id),
  organization_name TEXT NOT NULL CHECK (length(organization_name) BETWEEN 1 AND 100),
  document_version TEXT NOT NULL DEFAULT '' CHECK (length(document_version) <= 60),
  issued_on TEXT CHECK (date(issued_on) IS issued_on),
  valid_from TEXT CHECK (date(valid_from) IS valid_from),
  valid_until TEXT CHECK (date(valid_until) IS valid_until),
  file_id INTEGER REFERENCES patient_files(file_id),
  supersedes INTEGER REFERENCES received_documents(receipt_id),
  reverses INTEGER REFERENCES received_documents(receipt_id),
  note TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 200),
  actor INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL,
  CHECK (valid_from IS NULL OR valid_until IS NULL OR valid_from <= valid_until),
  CHECK (supersedes IS NULL OR reverses IS NULL)
);
CREATE INDEX received_documents_patient ON received_documents(patient_id);
CREATE INDEX received_documents_supersedes ON received_documents(supersedes) WHERE supersedes IS NOT NULL;
CREATE UNIQUE INDEX received_documents_reverses ON received_documents(reverses) WHERE reverses IS NOT NULL;
-- 1つの版の次の版は1つだけ。打ち消した版は数えないので、登録し間違えた次の版を打ち消せば、正しい版を登録し直せる。
CREATE TRIGGER received_documents_one_successor BEFORE INSERT ON received_documents
WHEN NEW.supersedes IS NOT NULL AND EXISTS (
  SELECT 1 FROM received_documents held WHERE held.supersedes = NEW.supersedes
    AND NOT EXISTS (SELECT 1 FROM received_documents undone WHERE undone.reverses = held.receipt_id))
BEGIN SELECT RAISE(ABORT, 'already_superseded'); END;
CREATE TRIGGER received_documents_append_only_update BEFORE UPDATE ON received_documents
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER received_documents_append_only_delete BEFORE DELETE ON received_documents
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
