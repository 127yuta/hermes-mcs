-- The office-side confirmation when one staff member hands brought-back residuals to another (#1953).
-- Append-only: a correction is a new row naming the one it corrects, never a rewrite.
-- Confirming changes no quantity anywhere: it is the fact of the comparison, nothing else.
CREATE TABLE pharmacy_handover_confirmations (
  confirmation_id INTEGER PRIMARY KEY,
  item_key INTEGER NOT NULL REFERENCES pharmacy_residual_items(item_key),
  item_version INTEGER NOT NULL CHECK(item_version>0),
  result TEXT NOT NULL CHECK(result IN ('match','mismatch')),
  actual_quantity REAL CHECK(actual_quantity IS NULL OR actual_quantity>=0),
  reason TEXT NOT NULL DEFAULT '' CHECK(length(reason)<=200),
  corrects INTEGER REFERENCES pharmacy_handover_confirmations(confirmation_id),
  confirmed_by INTEGER NOT NULL REFERENCES staff(staff_id),
  confirmed_at REAL NOT NULL,
  created_at REAL NOT NULL,
  CHECK ((result='match')=(actual_quantity IS NULL)),
  CHECK ((result='mismatch')=(length(reason)>0))
);
CREATE INDEX pharmacy_handover_confirmations_item ON pharmacy_handover_confirmations(item_key,item_version);
CREATE TRIGGER pharmacy_handover_confirmations_append_update BEFORE UPDATE ON pharmacy_handover_confirmations
BEGIN SELECT RAISE(ABORT,'append_only'); END;
CREATE TRIGGER pharmacy_handover_confirmations_append_delete BEFORE DELETE ON pharmacy_handover_confirmations
BEGIN SELECT RAISE(ABORT,'append_only'); END;
