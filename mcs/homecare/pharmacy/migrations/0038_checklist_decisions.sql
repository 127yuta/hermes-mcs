CREATE TABLE pharmacy_checklist_decisions (
  decision_id INTEGER PRIMARY KEY,
  row_code TEXT NOT NULL,
  edition INTEGER NOT NULL CHECK (edition > 0),
  row_digest TEXT NOT NULL CHECK (length(row_digest) = 64),
  state TEXT NOT NULL CHECK (state IN ('approved','stopped')),
  effective_from TEXT NOT NULL CHECK (length(effective_from) = 10),
  effective_until TEXT NOT NULL CHECK (effective_until = '' OR effective_until >= effective_from),
  source_title TEXT NOT NULL,
  source_section TEXT NOT NULL,
  source_quotation TEXT NOT NULL,
  source_origin TEXT NOT NULL CHECK (source_origin IN ('一次資料','転載')),
  source_checked_on TEXT NOT NULL,
  note TEXT NOT NULL CHECK (length(note) <= 500),
  actor_staff_id INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL
);
CREATE INDEX pharmacy_checklist_decisions_row ON pharmacy_checklist_decisions(row_code, edition, decision_id);
CREATE TRIGGER pharmacy_checklist_decisions_append_only_update BEFORE UPDATE ON pharmacy_checklist_decisions
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER pharmacy_checklist_decisions_append_only_delete BEFORE DELETE ON pharmacy_checklist_decisions
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
