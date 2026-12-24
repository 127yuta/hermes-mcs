CREATE TABLE pharmacy_dispensing_orders (
  order_id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  prescription_id INTEGER NOT NULL REFERENCES pharmacy_prescriptions(prescription_id),
  content_version INTEGER CHECK(content_version>0),
  content_digest TEXT CHECK(content_digest IS NULL OR length(content_digest)=64),
  episode_id INTEGER REFERENCES pharmacy_visit_episodes(episode_id),
  kind TEXT NOT NULL CHECK(kind IN ('regular','temporary','partial')),
  priority TEXT NOT NULL CHECK(priority IN ('normal','high','urgent')),
  due_on TEXT CHECK(due_on IS NULL OR date(due_on) IS due_on),
  status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','ready','cancelled')),
  step TEXT NOT NULL DEFAULT 'input' CHECK(step IN ('input','packaging','audit','stapling','set')),
  version INTEGER NOT NULL DEFAULT 1,
  created_by INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE UNIQUE INDEX pharmacy_dispensing_orders_open ON pharmacy_dispensing_orders(prescription_id,kind) WHERE status<>'cancelled';
CREATE INDEX pharmacy_dispensing_orders_board ON pharmacy_dispensing_orders(status,step,due_on);
CREATE TRIGGER pharmacy_dispensing_orders_patient_match_insert BEFORE INSERT ON pharmacy_dispensing_orders
WHEN (SELECT patient_id FROM pharmacy_prescriptions WHERE prescription_id=NEW.prescription_id) IS NOT NEW.patient_id
  OR (NEW.episode_id IS NOT NULL AND (SELECT patient_id FROM pharmacy_visit_episodes WHERE episode_id=NEW.episode_id) IS NOT NEW.patient_id)
BEGIN SELECT RAISE(ABORT,'patient_mismatch'); END;
CREATE TRIGGER pharmacy_dispensing_orders_patient_match_update BEFORE UPDATE ON pharmacy_dispensing_orders
WHEN (SELECT patient_id FROM pharmacy_prescriptions WHERE prescription_id=NEW.prescription_id) IS NOT NEW.patient_id
  OR (NEW.episode_id IS NOT NULL AND (SELECT patient_id FROM pharmacy_visit_episodes WHERE episode_id=NEW.episode_id) IS NOT NEW.patient_id)
BEGIN SELECT RAISE(ABORT,'patient_mismatch'); END;

CREATE TABLE pharmacy_dispensing_events (
  event_id INTEGER PRIMARY KEY,
  order_id INTEGER NOT NULL REFERENCES pharmacy_dispensing_orders(order_id),
  order_version INTEGER NOT NULL,
  step TEXT NOT NULL CHECK(step IN ('input','packaging','audit','stapling','set')),
  action TEXT NOT NULL CHECK(action IN ('start','done','not_applicable','remand','removal','restart','cancel')),
  checks_json TEXT NOT NULL DEFAULT '{}',
  reason TEXT NOT NULL DEFAULT '' CHECK(length(reason)<=500),
  same_person INTEGER NOT NULL DEFAULT 0 CHECK(same_person IN (0,1)),
  recheck_at TEXT,
  removal_json TEXT,
  actor_staff_id INTEGER NOT NULL REFERENCES staff(staff_id),
  at REAL NOT NULL,
  UNIQUE(order_id,order_version)
);
CREATE TRIGGER pharmacy_dispensing_events_append_only_update BEFORE UPDATE ON pharmacy_dispensing_events
BEGIN SELECT RAISE(ABORT,'append_only'); END;
CREATE TRIGGER pharmacy_dispensing_events_append_only_delete BEFORE DELETE ON pharmacy_dispensing_events
BEGIN SELECT RAISE(ABORT,'append_only'); END;
