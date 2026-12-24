-- 「薬歴へ写した」の印（#1418・#1417）。訪問記録ごとに、写した記録の版と要点の文の digest だけを持ち、文は持たない。
-- 印は人が押したときだけ付き、外すときは打ち消しの行を足す。追記だけで、行は変えも消しもしない。
CREATE TABLE pharmacy_chart_copies (
    copy_id INTEGER PRIMARY KEY AUTOINCREMENT,
    record_id INTEGER NOT NULL REFERENCES pharmacy_visit_records(record_id),
    patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
    record_version INTEGER NOT NULL CHECK (record_version >= 1),
    digest TEXT NOT NULL CHECK (length(digest) = 64),
    reverses INTEGER UNIQUE REFERENCES pharmacy_chart_copies(copy_id),
    actor_staff_id INTEGER NOT NULL REFERENCES staff(staff_id),
    created_at REAL NOT NULL
);
CREATE INDEX pharmacy_chart_copies_record ON pharmacy_chart_copies(record_id,copy_id);
CREATE TRIGGER pharmacy_chart_copies_append_only_update BEFORE UPDATE ON pharmacy_chart_copies
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER pharmacy_chart_copies_append_only_delete BEFORE DELETE ON pharmacy_chart_copies
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
