-- 外部の読み手（施設・関係機関）へ伝えた事実と、その人が確かめた事実の記録（#1185）。
-- どちらも行は足すだけで、誤りは打ち消しの行（reverses）で直す。打ち消しは1件につき1回。
-- 伝える対象は職種モジュールが宣言する。版と digest は、伝えた時点の内容を指す。
-- 方法の語彙はコードが持つ（表の CHECK で固定すると、語彙を足すたびに追記だけの表を作り直すことになる）。
CREATE TABLE communications (
  communication_id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  recipient_type TEXT NOT NULL CHECK (recipient_type IN ('facility', 'organization')),
  recipient_id INTEGER NOT NULL,
  recipient_contact_id INTEGER,
  subject_kind TEXT NOT NULL CHECK (length(subject_kind) BETWEEN 1 AND 60),
  subject_id INTEGER NOT NULL CHECK (subject_id >= 1),
  subject_version INTEGER NOT NULL CHECK (subject_version >= 1),
  subject_digest TEXT NOT NULL CHECK (length(subject_digest) BETWEEN 1 AND 64),
  summary TEXT NOT NULL CHECK (length(summary) BETWEEN 1 AND 200),
  method TEXT NOT NULL CHECK (length(method) BETWEEN 1 AND 20),
  told_on TEXT NOT NULL CHECK (date(told_on) IS told_on),
  reverses INTEGER UNIQUE REFERENCES communications(communication_id),
  actor INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL,
  CHECK (reverses IS NULL OR reverses < communication_id)
);
CREATE INDEX communications_patient ON communications(patient_id, communication_id);
CREATE INDEX communications_recipient ON communications(recipient_type, recipient_id, communication_id);
CREATE TRIGGER communications_append_only_update BEFORE UPDATE ON communications
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER communications_append_only_delete BEFORE DELETE ON communications
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
-- 確認は、伝達・予定表を渡した記録・文書の提供の記録のどれか1つを指す。渡した記録の側へは写さない。
-- confirmed_version と confirmed_digest は、確かめた内容の版。予定表は版を持たないので digest だけになる。
CREATE TABLE communication_confirmations (
  confirmation_id INTEGER PRIMARY KEY,
  communication_id INTEGER REFERENCES communications(communication_id),
  handover_id INTEGER REFERENCES schedule_handovers(handover_id),
  provision_id INTEGER REFERENCES document_provisions(provision_id),
  confirmed_by TEXT NOT NULL DEFAULT '' CHECK (length(confirmed_by) <= 60),
  confirmed_role TEXT NOT NULL DEFAULT '' CHECK (length(confirmed_role) <= 60),
  recipient_contact_id INTEGER,
  confirmed_on TEXT NOT NULL CHECK (date(confirmed_on) IS confirmed_on),
  confirmed_version INTEGER CHECK (confirmed_version >= 1),
  confirmed_digest TEXT NOT NULL CHECK (length(confirmed_digest) BETWEEN 1 AND 64),
  source TEXT NOT NULL CHECK (source IN ('staff', 'suggestion')),
  suggestion_id INTEGER REFERENCES suggestions(suggestion_id),
  reverses INTEGER UNIQUE REFERENCES communication_confirmations(confirmation_id),
  actor INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL,
  CHECK ((communication_id IS NOT NULL) + (handover_id IS NOT NULL) + (provision_id IS NOT NULL) = 1),
  CHECK (confirmed_by <> '' OR confirmed_role <> ''),
  CHECK ((source = 'suggestion') = (suggestion_id IS NOT NULL)),
  CHECK (reverses IS NULL OR reverses < confirmation_id)
);
CREATE INDEX communication_confirmations_communication ON communication_confirmations(communication_id);
CREATE INDEX communication_confirmations_handover ON communication_confirmations(handover_id);
CREATE INDEX communication_confirmations_provision ON communication_confirmations(provision_id);
CREATE TRIGGER communication_confirmations_append_only_update BEFORE UPDATE ON communication_confirmations
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER communication_confirmations_append_only_delete BEFORE DELETE ON communication_confirmations
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
