-- #1429: a prescription registered from a medication-notebook code keeps the day it was dispensed and a mark that
-- stops the same block of the same code from being registered twice while that prescription is in effect: a voided
-- one (a mistaken registration) leaves the code free to be registered again.
-- One way: a ledger with this migration is refused by the code before it; going back means restoring a backup.
-- Only new nullable columns: existing rows stay as they are (both NULL), and nothing is backfilled.
-- dispensed_on is the date on the code (the day the pharmacy dispensed), not when dispensing work was done (#437).
-- read_key is a hash of the code's contents and the block's position, never the contents themselves.
ALTER TABLE pharmacy_prescriptions ADD COLUMN dispensed_on TEXT
  CHECK (dispensed_on IS NULL OR (length(dispensed_on) = 10 AND date(dispensed_on) IS dispensed_on));
ALTER TABLE pharmacy_prescriptions ADD COLUMN read_key TEXT
  CHECK (read_key IS NULL OR (length(read_key) = 64 AND read_key NOT GLOB '*[^0-9a-f]*'));
CREATE UNIQUE INDEX pharmacy_prescriptions_read_key ON pharmacy_prescriptions(read_key)
  WHERE read_key IS NOT NULL AND voided_at IS NULL;
