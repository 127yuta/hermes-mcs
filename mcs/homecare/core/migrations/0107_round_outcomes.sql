-- 巡回の中の1人ずつの記録（#570）。追記だけ。同じ子訪問に経過を残せる（不在の後で会えた等）。
-- 「不在」を記録しても訪問の取消・入院の推定・連絡済みにはならない。取消は既存の明示操作。
CREATE TABLE round_outcomes (
  round_outcome_id INTEGER PRIMARY KEY,
  visit_id INTEGER NOT NULL REFERENCES visits(visit_id),
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  outcome TEXT NOT NULL CHECK (outcome IN ('confirmed', 'followup', 'proposal', 'absent')),
  note TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 200),
  at REAL NOT NULL,
  staff_id INTEGER NOT NULL REFERENCES staff(staff_id)
);
CREATE INDEX round_outcomes_visit ON round_outcomes(visit_id, at);
CREATE TRIGGER round_outcomes_no_update BEFORE UPDATE ON round_outcomes
BEGIN SELECT RAISE(ABORT, 'round_outcomes is append-only'); END;
CREATE TRIGGER round_outcomes_no_delete BEFORE DELETE ON round_outcomes
BEGIN SELECT RAISE(ABORT, 'round_outcomes is append-only'); END;
