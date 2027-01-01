-- Structured shift hours of a facility contact (#571). Free-text time_band stays for what times cannot express.
-- Empty means unstructured; both set means the window starts_at <= t < ends_at, overnight when starts_at > ends_at.
ALTER TABLE facility_contacts ADD COLUMN starts_at TEXT NOT NULL DEFAULT '' CHECK (starts_at='' OR starts_at GLOB '[0-9][0-9]:[0-9][0-9]');
ALTER TABLE facility_contacts ADD COLUMN ends_at TEXT NOT NULL DEFAULT '' CHECK (ends_at='' OR ends_at GLOB '[0-9][0-9]:[0-9][0-9]');
