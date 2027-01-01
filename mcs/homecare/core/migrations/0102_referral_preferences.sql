-- Confirmed request conditions of an inquiry (#1950): only what the requester actually confirmed,
-- each nullable so unconfirmed items never become invented defaults.
ALTER TABLE referrals ADD COLUMN preferred_timeframe TEXT CHECK (preferred_timeframe IS NULL OR length(preferred_timeframe) <= 100);
ALTER TABLE referrals ADD COLUMN preferred_frequency TEXT CHECK (preferred_frequency IS NULL OR length(preferred_frequency) <= 100);
ALTER TABLE referrals ADD COLUMN contact_condition TEXT CHECK (contact_condition IS NULL OR length(contact_condition) <= 200);
ALTER TABLE referrals ADD COLUMN discharge_on TEXT CHECK (discharge_on IS NULL OR discharge_on GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]');
