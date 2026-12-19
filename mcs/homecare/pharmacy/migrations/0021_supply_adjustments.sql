-- Human adjustments of the supply expectations (#624). A pharmacist's correction is a row that stays forever:
-- never edited in place, never deleted; cancelling marks the row. Whether it still applies is decided at read
-- time — it drops out when the prescription it was based on stops being the newest of its source.
CREATE TABLE pharmacy_supply_adjustments (
  adjustment_id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  -- next: the next-prescription expectation; runout: the first supply gap.
  kind TEXT NOT NULL CHECK (kind IN ('next', 'runout')),
  adjusted_on TEXT NOT NULL CHECK (adjusted_on GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
  reason TEXT NOT NULL CHECK (length(trim(reason)) BETWEEN 1 AND 200),
  basis_prescription_id INTEGER NOT NULL REFERENCES pharmacy_prescriptions(prescription_id),
  -- The basis prescription's source at write time, for grouping; may be empty for unlinked history.
  source_id INTEGER REFERENCES pharmacy_rx_sources(source_id),
  cancelled_at REAL,
  cancelled_by INTEGER REFERENCES staff(staff_id),
  version INTEGER NOT NULL DEFAULT 1,
  created_by INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  -- Cancellation is complete or absent as a whole; held by the writes being the only writers, as with voids.
  CHECK ((cancelled_at IS NULL) = (cancelled_by IS NULL))
);
CREATE INDEX pharmacy_supply_adjustments_patient ON pharmacy_supply_adjustments(patient_id, kind);
