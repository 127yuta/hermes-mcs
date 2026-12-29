-- 推論の候補を人がどう扱ったかの記録（#1111）。確定のときだけ、候補のあった項目ごとに1行を足し、直さない。
-- 候補と確定した値の文面は持たない。session_id は候補を作った生成の番号で、生成の束縛は30日で消えるため外部キーにしない。
-- level は修正の分類。語彙はコードが持つ（表の CHECK で固定すると、語彙を足すたびに表を作り直すことになる）。
CREATE TABLE document_feedback (
  feedback_id INTEGER PRIMARY KEY,
  document_id INTEGER NOT NULL,
  confirmed_version INTEGER NOT NULL,
  item TEXT NOT NULL CHECK (length(item) BETWEEN 1 AND 63),
  session_id TEXT NOT NULL CHECK (length(session_id) = 32),
  outcome TEXT NOT NULL CHECK (outcome IN ('accepted', 'edited', 'rejected')),
  level TEXT NOT NULL DEFAULT 'undetermined' CHECK (length(level) BETWEEN 1 AND 20),
  actor INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL,
  UNIQUE (document_id, confirmed_version, item),
  FOREIGN KEY (document_id, confirmed_version) REFERENCES document_versions(document_id, confirmed_version)
);
CREATE TRIGGER document_feedback_append_only_update BEFORE UPDATE ON document_feedback
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER document_feedback_append_only_delete BEFORE DELETE ON document_feedback
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
