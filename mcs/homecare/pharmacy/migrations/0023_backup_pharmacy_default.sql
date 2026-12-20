-- The backup-pharmacy default named one specific real pharmacy association, which does not belong
-- in a ledger schema distributed across regions and professions. SQLite cannot alter a column
-- default, so the table is rebuilt with an empty default. Every write path already supplies the
-- column explicitly, so no row changes meaning: the copy is verbatim and no existing value is rewritten.
CREATE TABLE pharmacy_cooperation_enrollments_new (
  enrollment_id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL UNIQUE REFERENCES patients(patient_id),
  status TEXT NOT NULL DEFAULT 'preparing' CHECK (status IN ('preparing', 'active', 'suspended', 'ended')),
  contracted INTEGER NOT NULL DEFAULT 0 CHECK (contracted IN (0, 1)),
  contracted_on TEXT CHECK (contracted_on IS NULL OR date(contracted_on) IS contracted_on),
  patient_explained INTEGER NOT NULL DEFAULT 0 CHECK (patient_explained IN (0, 1)),
  professions_explained INTEGER NOT NULL DEFAULT 0 CHECK (professions_explained IN (0, 1)),
  initial_document_delivered INTEGER NOT NULL DEFAULT 0 CHECK (initial_document_delivered IN (0, 1)),
  backup_pharmacy_name TEXT NOT NULL DEFAULT '' CHECK (length(backup_pharmacy_name) <= 100),
  note TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 500),
  version INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  ended_on TEXT CHECK (ended_on IS NULL OR date(ended_on) IS ended_on),
  end_reason TEXT NOT NULL DEFAULT '' CHECK (length(end_reason) <= 100),
  initial_document_delivered_on TEXT CHECK (initial_document_delivered_on IS NULL OR date(initial_document_delivered_on) IS initial_document_delivered_on),
  professions_explained_detail TEXT NOT NULL DEFAULT '' CHECK (length(professions_explained_detail) <= 200)
);
INSERT INTO pharmacy_cooperation_enrollments_new (
  enrollment_id, patient_id, status, contracted, contracted_on, patient_explained, professions_explained,
  initial_document_delivered, backup_pharmacy_name, note, version, created_at, updated_at,
  ended_on, end_reason, initial_document_delivered_on, professions_explained_detail
)
SELECT enrollment_id, patient_id, status, contracted, contracted_on, patient_explained, professions_explained,
       initial_document_delivered, backup_pharmacy_name, note, version, created_at, updated_at,
       ended_on, end_reason, initial_document_delivered_on, professions_explained_detail
FROM pharmacy_cooperation_enrollments;
DROP TABLE pharmacy_cooperation_enrollments;
ALTER TABLE pharmacy_cooperation_enrollments_new RENAME TO pharmacy_cooperation_enrollments;
CREATE INDEX coop_enrollments_status ON pharmacy_cooperation_enrollments(status, patient_id);
