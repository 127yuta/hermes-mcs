-- Preserve the original room, chart and staff decision while a published
-- room no longer proves that identity. A hold never reassigns a patient.
ALTER TABLE mcs_patient_channels ADD COLUMN hold_reason TEXT
    CHECK (hold_reason IN ('identity_changed', 'ambiguous', 'inactive'));

-- The room IDs that must be checked together to lift an ambiguity.
ALTER TABLE mcs_patient_channels ADD COLUMN review_projects TEXT;
