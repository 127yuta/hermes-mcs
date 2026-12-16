-- WebAuthn registration needs the opaque credential ID to exclude an existing passkey.
-- Older credentials can still sign in and populate it on their next verified assertion.
ALTER TABLE staff_passkeys ADD COLUMN credential_id TEXT CHECK(length(credential_id) BETWEEN 2 AND 1364);
