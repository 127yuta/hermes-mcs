-- A meeting blocks staff time before and after the session only when travel was specified.
ALTER TABLE patient_meetings ADD COLUMN travel_before INTEGER NOT NULL DEFAULT 0
  CHECK (travel_before BETWEEN 0 AND 1439);
ALTER TABLE patient_meetings ADD COLUMN travel_after INTEGER NOT NULL DEFAULT 0
  CHECK (travel_after BETWEEN 0 AND 1439);
