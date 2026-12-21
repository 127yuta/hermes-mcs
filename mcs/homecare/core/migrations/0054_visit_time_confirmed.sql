-- A visit time communicated to the patient is an exact appointment. Do not infer it from old entries.
ALTER TABLE visits ADD COLUMN time_confirmed INTEGER NOT NULL DEFAULT 0
  CHECK(time_confirmed IN (0, 1) AND (time_confirmed=0 OR start_time IS NOT NULL));
