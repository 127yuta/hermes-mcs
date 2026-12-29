-- 訪問会話からの約束用件化・変更時再確認・次回訪問質問戻しの追記専用台帳を設ける（#1703・#1705・#1706）。

-- VA44 (#1703): 選択範囲から作成した既存の次回確認・照会・連絡・タスクへの重複防止・冪等リンク。
CREATE TABLE pharmacy_transcript_promise_links (
  promise_link_id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  visit_id INTEGER NOT NULL REFERENCES visits(visit_id),
  fact_id INTEGER NOT NULL REFERENCES pharmacy_hearing_facts(fact_id),
  target_kind TEXT NOT NULL CHECK (target_kind IN ('carryover','inquiry','contact','task')),
  target_id INTEGER NOT NULL CHECK (target_id > 0),
  counterparty TEXT NOT NULL DEFAULT '' CHECK (length(counterparty) <= 80),
  assignee_kind TEXT NOT NULL CHECK (assignee_kind IN ('pharmacy_staff','family','patient','other','undecided')),
  assignee_staff_id INTEGER REFERENCES staff(staff_id),
  due_on TEXT NOT NULL DEFAULT '',
  hold_reason TEXT NOT NULL DEFAULT '' CHECK (length(hold_reason) <= 200),
  status TEXT NOT NULL CHECK (status IN ('open','answered','cancelled','deferred')),
  operation_id TEXT NOT NULL UNIQUE CHECK (length(operation_id) BETWEEN 8 AND 80),
  actor INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL
);
CREATE INDEX pharmacy_transcript_promise_links_patient ON pharmacy_transcript_promise_links(patient_id, visit_id, promise_link_id);
CREATE INDEX pharmacy_transcript_promise_links_fact ON pharmacy_transcript_promise_links(fact_id, target_kind, target_id);
CREATE TRIGGER pharmacy_transcript_promise_links_append_only_update BEFORE UPDATE ON pharmacy_transcript_promise_links
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER pharmacy_transcript_promise_links_append_only_delete BEFORE DELETE ON pharmacy_transcript_promise_links
BEGIN SELECT RAISE(ABORT, 'append_only'); END;

-- VA46 (#1705): 発言・確認版・範囲・役割の変更で影響を受けた採用先・未解決用件の再確認キュー。
CREATE TABLE pharmacy_transcript_reconfirmations (
  reconfirm_id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  visit_id INTEGER NOT NULL REFERENCES visits(visit_id),
  audio_id INTEGER NOT NULL REFERENCES visit_audio(audio_id),
  segment_n INTEGER NOT NULL CHECK (segment_n >= 0),
  target_kind TEXT NOT NULL CHECK (target_kind IN ('record','hearing_use','report','promise','carryover','plan')),
  target_id INTEGER NOT NULL CHECK (target_id > 0),
  target_field TEXT NOT NULL DEFAULT '' CHECK (length(target_field) <= 60),
  target_version INTEGER NOT NULL DEFAULT 1 CHECK (target_version > 0),
  reasons_json TEXT NOT NULL CHECK (json_valid(reasons_json) AND json_type(reasons_json)='array'),
  status TEXT NOT NULL CHECK (status IN ('pending','resolved','dismissed')),
  operation_id TEXT NOT NULL UNIQUE CHECK (length(operation_id) BETWEEN 8 AND 80),
  actor INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL
);
CREATE INDEX pharmacy_transcript_reconfirmations_patient ON pharmacy_transcript_reconfirmations(patient_id, visit_id, reconfirm_id);
CREATE INDEX pharmacy_transcript_reconfirmations_target ON pharmacy_transcript_reconfirmations(target_kind, target_id, target_field);
CREATE TRIGGER pharmacy_transcript_reconfirmations_append_only_update BEFORE UPDATE ON pharmacy_transcript_reconfirmations
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER pharmacy_transcript_reconfirmations_append_only_delete BEFORE DELETE ON pharmacy_transcript_reconfirmations
BEGIN SELECT RAISE(ABORT, 'append_only'); END;

-- VA47 (#1706): 前回の聞き残しを次回訪問前の1枚へ戻す質問管理（追記専用・手動解決）。
CREATE TABLE pharmacy_transcript_next_questions (
  question_id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  source_visit_id INTEGER NOT NULL REFERENCES visits(visit_id),
  fact_id INTEGER REFERENCES pharmacy_hearing_facts(fact_id),
  target_visit_id INTEGER REFERENCES visits(visit_id),
  method TEXT NOT NULL CHECK (method IN ('patient','companion','physical','phone_ok','undecided')),
  drug_name TEXT NOT NULL DEFAULT '' CHECK (length(drug_name) <= 120),
  storage_location TEXT NOT NULL DEFAULT '' CHECK (length(storage_location) <= 80),
  question_summary TEXT NOT NULL CHECK (length(question_summary) BETWEEN 1 AND 200),
  reason TEXT NOT NULL DEFAULT '' CHECK (length(reason) <= 200),
  state TEXT NOT NULL CHECK (state IN ('open','candidate_resolved','partial','answered','carried_over')),
  resolution_note TEXT NOT NULL DEFAULT '' CHECK (length(resolution_note) <= 200),
  supersedes INTEGER UNIQUE REFERENCES pharmacy_transcript_next_questions(question_id),
  operation_id TEXT NOT NULL UNIQUE CHECK (length(operation_id) BETWEEN 8 AND 80),
  actor INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL
);
CREATE INDEX pharmacy_transcript_next_questions_patient ON pharmacy_transcript_next_questions(patient_id, source_visit_id, question_id);
CREATE TRIGGER pharmacy_transcript_next_questions_append_only_update BEFORE UPDATE ON pharmacy_transcript_next_questions
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER pharmacy_transcript_next_questions_append_only_delete BEFORE DELETE ON pharmacy_transcript_next_questions
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
