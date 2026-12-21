-- NULL retains the provisional duration. Never infer planned time from actual times.
ALTER TABLE visits ADD COLUMN planned_minutes INTEGER
  CHECK(planned_minutes IS NULL OR (typeof(planned_minutes)='integer' AND planned_minutes BETWEEN 1 AND 600));
