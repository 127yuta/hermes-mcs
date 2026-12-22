-- Update-only sign-in for registered developers. Kept apart from staff sessions: these rows never
-- open a patient screen, and a staff session never becomes one of these.
CREATE TABLE developer_links (
  token_hash TEXT PRIMARY KEY,
  tailscale_login TEXT NOT NULL CHECK (length(trim(tailscale_login)) > 0),
  created_at REAL NOT NULL,
  expires_at REAL NOT NULL,
  used_at REAL,
  revoked_at REAL
) WITHOUT ROWID;

CREATE TABLE developer_sessions (
  session_hash TEXT PRIMARY KEY,
  tailscale_login TEXT NOT NULL CHECK (length(trim(tailscale_login)) > 0),
  device_key TEXT,
  created_at REAL NOT NULL,
  expires_at REAL NOT NULL,
  revoked_at REAL
) WITHOUT ROWID;
