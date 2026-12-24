ALTER TABLE visits ADD COLUMN purposes TEXT NOT NULL DEFAULT '[]'
  CHECK(json_valid(purposes) AND json_type(purposes)='array' AND json_array_length(purposes)<=3);
ALTER TABLE visits ADD COLUMN purpose_note TEXT NOT NULL DEFAULT '' CHECK(length(purpose_note)<=100);
ALTER TABLE visits ADD COLUMN cause TEXT;
ALTER TABLE visits ADD COLUMN cause_ref TEXT;
ALTER TABLE visits ADD COLUMN request_on TEXT;
ALTER TABLE visits ADD COLUMN request_note TEXT NOT NULL DEFAULT '' CHECK(length(request_note)<=200);
ALTER TABLE visits ADD COLUMN outcome TEXT NOT NULL DEFAULT '' CHECK(length(outcome)<=100);
