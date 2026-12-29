-- 宛先ごとの報告書を薬歴に写した事実。訪問記録の要点を写した印とは別に、確定版だけを参照する。
CREATE TABLE pharmacy_report_copies (
    copy_id INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
    document_id INTEGER NOT NULL,
    confirmed_version INTEGER NOT NULL CHECK (confirmed_version >= 1),
    reverses INTEGER UNIQUE REFERENCES pharmacy_report_copies(copy_id),
    actor_staff_id INTEGER NOT NULL REFERENCES staff(staff_id),
    created_at REAL NOT NULL,
    FOREIGN KEY (document_id, confirmed_version) REFERENCES document_versions(document_id, confirmed_version)
);
CREATE INDEX pharmacy_report_copies_document ON pharmacy_report_copies(document_id,confirmed_version,copy_id);
CREATE TRIGGER pharmacy_report_copies_append_only_update BEFORE UPDATE ON pharmacy_report_copies
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER pharmacy_report_copies_append_only_delete BEFORE DELETE ON pharmacy_report_copies
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
