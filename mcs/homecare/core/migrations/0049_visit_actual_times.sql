-- When a done visit actually started and ended, at the site's wall clock, beside the planned start_time.
-- NULL means not recorded; an end on the day after visit_date carries actual_end_next_day = 1.
-- Added columns only: existing rows keep their values and read as not recorded.
ALTER TABLE visits ADD COLUMN actual_start_time TEXT
  CHECK (actual_start_time IS NULL OR actual_start_time GLOB '[0-2][0-9]:[0-5][0-9]');
ALTER TABLE visits ADD COLUMN actual_end_time TEXT
  CHECK (actual_end_time IS NULL OR actual_end_time GLOB '[0-2][0-9]:[0-5][0-9]');
ALTER TABLE visits ADD COLUMN actual_end_next_day INTEGER
  CHECK (actual_end_next_day IS NULL OR actual_end_next_day IN (0, 1));
