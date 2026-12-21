-- Published files are immutable. The latest successful row selects a generation atomically.
CREATE TABLE visit_map_updates (
  update_id INTEGER PRIMARY KEY,
  requested_by INTEGER NOT NULL REFERENCES staff(staff_id),
  started REAL NOT NULL,
  finished REAL,
  radius REAL NOT NULL CHECK(radius > 0),
  office_hash TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('running','cancelling','cancelled','failed','ready','current','restored')),
  problem TEXT,
  edition TEXT,
  file_id TEXT,
  digest TEXT,
  bytes INTEGER,
  lines INTEGER,
  arcs INTEGER,
  CHECK((status IN ('running','cancelling')) = (finished IS NULL)),
  CHECK(status NOT IN ('ready','restored') OR
        (file_id IS NOT NULL AND length(file_id)=32 AND digest IS NOT NULL AND length(digest)=64
         AND edition IS NOT NULL AND bytes IS NOT NULL AND bytes>0 AND lines IS NOT NULL AND lines>0
         AND arcs IS NOT NULL AND arcs>=0))
);
CREATE INDEX visit_map_updates_published ON visit_map_updates(update_id DESC) WHERE status IN ('ready','restored');
CREATE UNIQUE INDEX visit_map_updates_running ON visit_map_updates((1)) WHERE status IN ('running','cancelling');
CREATE TRIGGER visit_map_updates_no_delete BEFORE DELETE ON visit_map_updates
BEGIN
  SELECT RAISE(ABORT,'immutable_map_update');
END;
CREATE TRIGGER visit_map_updates_complete_once BEFORE UPDATE ON visit_map_updates
WHEN OLD.status NOT IN ('running','cancelling') OR NEW.status='running'
  OR (OLD.status='cancelling' AND NEW.status NOT IN ('cancelled','failed'))
  OR NEW.update_id IS NOT OLD.update_id OR NEW.requested_by IS NOT OLD.requested_by
  OR NEW.started IS NOT OLD.started OR NEW.radius IS NOT OLD.radius OR NEW.office_hash IS NOT OLD.office_hash
BEGIN
  SELECT RAISE(ABORT,'immutable_map_update');
END;
