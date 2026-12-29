-- 患者・家族へ交付した文書の記録（#1344）。受け取った文書の台帳（received_documents）と対になる全職種共通の台帳。
-- 種類の符号は職種モジュールの宣言（Module.delivered_kinds）が持つ（<module>.<name>）。
-- template_version は交付時の連絡先・様式の版番号（0 は版管理なし・旧記録からの引き継ぎ等）。
-- 誤りは打ち消しの行（reverses）で直し、打ち消しは1件につき1回に限る。
CREATE TABLE delivered_documents (
  delivery_id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  doc_kind TEXT NOT NULL CHECK (length(doc_kind) BETWEEN 3 AND 127),
  template_version INTEGER NOT NULL DEFAULT 0 CHECK (template_version >= 0),
  delivered_on TEXT NOT NULL CHECK (date(delivered_on) IS delivered_on),
  method TEXT NOT NULL DEFAULT 'hand' CHECK (method IN ('hand', 'bag', 'mail', 'other')),
  recipient TEXT NOT NULL DEFAULT '' CHECK (length(recipient) <= 100),
  note TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 200),
  reverses INTEGER REFERENCES delivered_documents(delivery_id),
  actor INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL
);
CREATE INDEX delivered_documents_patient ON delivered_documents(patient_id, doc_kind, delivered_on);
CREATE INDEX delivered_documents_kind ON delivered_documents(doc_kind);
CREATE UNIQUE INDEX delivered_documents_reverses ON delivered_documents(reverses) WHERE reverses IS NOT NULL;
CREATE TRIGGER delivered_documents_append_only_update BEFORE UPDATE ON delivered_documents
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER delivered_documents_append_only_delete BEFORE DELETE ON delivered_documents
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
