-- Tailscale node approvals survive software updates. They never substitute for staff authentication.
CREATE TABLE staff_devices (
  device_key TEXT PRIMARY KEY CHECK(length(device_key)=64),
  owner_key TEXT NOT NULL CHECK(length(owner_key)=64),
  label TEXT NOT NULL,
  mode TEXT NOT NULL CHECK(mode IN ('personal','shared','revoked')),
  staff_id INTEGER REFERENCES staff(staff_id),
  revision INTEGER NOT NULL DEFAULT 1,
  changed_at REAL NOT NULL,
  CHECK ((mode='personal') = (staff_id IS NOT NULL))
);
CREATE TABLE staff_device_events (
  event_id INTEGER PRIMARY KEY,
  device_key TEXT NOT NULL REFERENCES staff_devices(device_key),
  mode TEXT NOT NULL,
  staff_id INTEGER REFERENCES staff(staff_id),
  source TEXT NOT NULL,
  at REAL NOT NULL
);
CREATE TABLE staff_passkeys (
  credential_hash TEXT PRIMARY KEY CHECK(length(credential_hash)=64),
  staff_id INTEGER NOT NULL REFERENCES staff(staff_id),
  rp_id TEXT NOT NULL,
  user_handle TEXT NOT NULL,
  public_key BLOB NOT NULL CHECK(length(public_key)=65),
  sign_count INTEGER NOT NULL CHECK(sign_count BETWEEN 0 AND 4294967295),
  backup_eligible INTEGER NOT NULL CHECK(backup_eligible IN (0,1)),
  created_at REAL NOT NULL,
  last_used_at REAL,
  revoked_at REAL
);
CREATE INDEX staff_passkeys_member ON staff_passkeys(staff_id, rp_id);
-- The old rows remain intact. The first verified personal request binds an old session to its node.
ALTER TABLE staff_sessions ADD COLUMN device_key TEXT REFERENCES staff_devices(device_key);
ALTER TABLE staff_sessions ADD COLUMN passkey_hash TEXT REFERENCES staff_passkeys(credential_hash);
ALTER TABLE staff_sessions ADD COLUMN idle_deadline REAL;
CREATE INDEX staff_sessions_device ON staff_sessions(device_key);
ALTER TABLE staff_enrollments ADD COLUMN device_key TEXT REFERENCES staff_devices(device_key);
CREATE INDEX staff_enrollments_device ON staff_enrollments(device_key);
