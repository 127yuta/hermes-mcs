-- One snapshot per save, including an empty selection after the last chip is cleared.
CREATE TABLE pharmacy_visit_record_choices (
  record_id INTEGER NOT NULL REFERENCES pharmacy_visit_records(record_id),
  saved_version INTEGER NOT NULL CHECK(saved_version > 0),
  choices_json TEXT NOT NULL,
  PRIMARY KEY (record_id, saved_version)
);
CREATE TRIGGER pharmacy_visit_record_choices_no_update BEFORE UPDATE ON pharmacy_visit_record_choices
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER pharmacy_visit_record_choices_no_delete BEFORE DELETE ON pharmacy_visit_record_choices
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
