ALTER TABLE pharmacy_visit_records ADD COLUMN contact_physician TEXT NOT NULL DEFAULT '' CHECK (length(contact_physician) <= 1000);
ALTER TABLE pharmacy_visit_records ADD COLUMN contact_team TEXT NOT NULL DEFAULT '' CHECK (length(contact_team) <= 1000);
ALTER TABLE pharmacy_visit_records ADD COLUMN adverse_event TEXT NOT NULL DEFAULT '' CHECK (adverse_event IN ('', 'yes', 'no', 'unknown'));
ALTER TABLE pharmacy_visit_records ADD COLUMN leftover_adjustment TEXT NOT NULL DEFAULT '' CHECK (leftover_adjustment IN ('', 'needed', 'not_needed'));
