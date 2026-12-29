-- Remaining days counted at a visit (#638), one row per visit and prescription source; saving again updates it.
-- remaining_days: 0 is "none left", NULL is "not checked". Drug quantities (0034) stay a separate record.
-- The basis prescription names the source: a merge or a newer prescription is resolved at read time, as for 0022.
-- One way: a ledger with this migration is refused by the code before it; going back means restoring a backup.
CREATE TABLE pharmacy_supply_observations (
  observation_id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  visit_id INTEGER NOT NULL REFERENCES visits(visit_id),
  basis_prescription_id INTEGER NOT NULL REFERENCES pharmacy_prescriptions(prescription_id),
  -- The basis prescription's version and source as the screen showed them.
  basis_version INTEGER NOT NULL,
  source_id INTEGER REFERENCES pharmacy_rx_sources(source_id),
  remaining_days INTEGER CHECK (typeof(remaining_days) IN ('integer','null') AND remaining_days BETWEEN 0 AND 365),
  includes_visit_day INTEGER CHECK (includes_visit_day IN (0,1)),
  -- previous: only what was left before the basis prescription, which is untouched; all: everything at hand.
  covers TEXT CHECK (covers IN ('previous','all')),
  -- Who entered this count; confirming it unchanged does not replace them.
  recorded_by INTEGER NOT NULL REFERENCES staff(staff_id),
  -- Only a count a pharmacist confirmed is read for a forecast.
  confirmed_by INTEGER REFERENCES staff(staff_id),
  confirmed_at REAL,
  version INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  CHECK ((remaining_days IS NULL)=(includes_visit_day IS NULL) AND (remaining_days IS NULL)=(covers IS NULL)),
  CHECK ((confirmed_by IS NULL)=(confirmed_at IS NULL)),
  CHECK (confirmed_by IS NULL OR remaining_days IS NOT NULL)
);
CREATE UNIQUE INDEX pharmacy_supply_observations_visit ON pharmacy_supply_observations(visit_id,basis_prescription_id);
CREATE INDEX pharmacy_supply_observations_patient ON pharmacy_supply_observations(patient_id);
CREATE TRIGGER pharmacy_supply_observations_patient_INSERT BEFORE INSERT ON pharmacy_supply_observations
WHEN NEW.patient_id IS NOT (SELECT patient_id FROM visits WHERE visit_id=NEW.visit_id)
  OR NEW.patient_id IS NOT (SELECT patient_id FROM pharmacy_prescriptions WHERE prescription_id=NEW.basis_prescription_id)
BEGIN SELECT RAISE(ABORT,'patient_mismatch'); END;
CREATE TRIGGER pharmacy_supply_observations_patient_UPDATE BEFORE UPDATE ON pharmacy_supply_observations
WHEN NEW.patient_id IS NOT (SELECT patient_id FROM visits WHERE visit_id=NEW.visit_id)
  OR NEW.patient_id IS NOT (SELECT patient_id FROM pharmacy_prescriptions WHERE prescription_id=NEW.basis_prescription_id)
BEGIN SELECT RAISE(ABORT,'patient_mismatch'); END;
