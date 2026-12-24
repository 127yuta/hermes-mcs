CREATE TABLE visit_carryovers (
  carryover_id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  from_visit_id INTEGER NOT NULL REFERENCES visits(visit_id),
  body TEXT NOT NULL CHECK(length(trim(body)) BETWEEN 1 AND 200),
  actor INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL
);
CREATE INDEX visit_carryovers_patient ON visit_carryovers(patient_id, carryover_id);
CREATE TABLE visit_carryover_marks (
  mark_id INTEGER PRIMARY KEY,
  carryover_id INTEGER NOT NULL REFERENCES visit_carryovers(carryover_id),
  visit_id INTEGER REFERENCES visits(visit_id),
  action TEXT NOT NULL CHECK(action IN ('checked','carried','withdrawn')),
  note TEXT NOT NULL DEFAULT '' CHECK(length(note)<=200),
  actor INTEGER NOT NULL REFERENCES staff(staff_id),
  at REAL NOT NULL,
  CHECK(action='withdrawn' OR visit_id IS NOT NULL)
);
CREATE INDEX visit_carryover_marks_parent ON visit_carryover_marks(carryover_id, mark_id);
CREATE TRIGGER visit_carryovers_append_only_update BEFORE UPDATE ON visit_carryovers
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER visit_carryovers_append_only_delete BEFORE DELETE ON visit_carryovers
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER visit_carryover_marks_append_only_update BEFORE UPDATE ON visit_carryover_marks
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER visit_carryover_marks_append_only_delete BEFORE DELETE ON visit_carryover_marks
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
