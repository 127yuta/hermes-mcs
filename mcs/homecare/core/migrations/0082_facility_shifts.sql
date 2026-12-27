-- Current office-entered information only. No inferred assignment or link to people or rooms.
ALTER TABLE facilities ADD COLUMN night_nursing TEXT NOT NULL DEFAULT ''
    CHECK (night_nursing IN ('', 'onsite', 'on_call', 'absent', 'unknown'));
ALTER TABLE facilities ADD COLUMN mcs_organization TEXT NOT NULL DEFAULT ''
    CHECK (length(mcs_organization) <= 100);
