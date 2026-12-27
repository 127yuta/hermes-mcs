-- The remaining-days count (0049) a correction (0022) was taken from, and its version then (#638). Both stay empty
-- for a pharmacist's own date and for every row written before this. A later recount never rewrites the correction.
-- One way: a ledger with this migration is refused by the code before it; going back means restoring a backup.
ALTER TABLE pharmacy_supply_adjustments ADD COLUMN observation_id INTEGER
  REFERENCES pharmacy_supply_observations(observation_id);
ALTER TABLE pharmacy_supply_adjustments ADD COLUMN observation_version INTEGER
  CHECK ((observation_id IS NULL)=(observation_version IS NULL) AND (observation_version IS NULL OR observation_version>0));
