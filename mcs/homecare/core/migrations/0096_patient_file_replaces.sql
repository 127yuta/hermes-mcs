-- Linking a re-registered patient file to the version it replaces (#943). NULL means no known predecessor.
ALTER TABLE patient_files ADD COLUMN replaces INTEGER REFERENCES patient_files(file_id);
