-- Changes to an appointment's checklist are separate from clinical completion, billing or receipt of funds.
CREATE TABLE pharmacy_visit_tasks (
    task_revision INTEGER PRIMARY KEY AUTOINCREMENT,
    visit_id INTEGER NOT NULL REFERENCES visits(visit_id),
    collection TEXT NOT NULL CHECK (collection IN ('none','pending','waiting','collected','waived')),
    method TEXT NOT NULL CHECK (method IN ('','cash','transfer','debit','cashless','other')),
    amount_yen INTEGER CHECK (amount_yen BETWEEN 1 AND 99999999),
    service_on TEXT NOT NULL DEFAULT '',
    prescription TEXT NOT NULL CHECK (prescription IN ('none','pending','done')),
    paperwork TEXT NOT NULL CHECK (paperwork IN ('none','pending','done')),
    claim TEXT NOT NULL CHECK (claim IN ('none','pending','submitted')),
    actor_staff_id INTEGER NOT NULL REFERENCES staff(staff_id),
    at REAL NOT NULL,
    CHECK (collection NOT IN ('waiting','collected') OR method!=''),
    CHECK (collection!='none' OR (method='' AND amount_yen IS NULL))
);
CREATE INDEX pharmacy_visit_tasks_visit ON pharmacy_visit_tasks(visit_id,task_revision);
CREATE TRIGGER pharmacy_visit_tasks_append_only_update BEFORE UPDATE ON pharmacy_visit_tasks
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER pharmacy_visit_tasks_append_only_delete BEFORE DELETE ON pharmacy_visit_tasks
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
