-- Visit episodes and work items (#447): one episode per home visit tracks where the visit stands,
-- and work items are the unit of human work hanging off it. Phase transitions and clinical workflow
-- are later issues; here an episode is created planned and work items open.
CREATE TABLE pharmacy_visit_episodes (
  episode_id INTEGER PRIMARY KEY,
  visit_id INTEGER NOT NULL UNIQUE REFERENCES visits(visit_id),
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  phase TEXT NOT NULL DEFAULT 'planned' CHECK (phase IN ('planned', 'departed', 'onsite', 'visit_finished', 'blocked', 'cancelled')),
  accompanying TEXT NOT NULL DEFAULT 'unknown' CHECK (accompanying IN ('unknown', 'yes', 'no')),
  departed_at REAL,
  onsite_at REAL,
  visit_finished_at REAL,
  cancelled_at REAL,
  blocked_reason TEXT CHECK (blocked_reason IS NULL OR length(blocked_reason) <= 500),
  cancel_reason TEXT CHECK (cancel_reason IS NULL OR length(cancel_reason) <= 500),
  version INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  CHECK (phase != 'blocked' OR (blocked_reason IS NOT NULL AND length(trim(blocked_reason)) BETWEEN 1 AND 500)),
  CHECK (phase != 'cancelled' OR (cancel_reason IS NOT NULL AND length(trim(cancel_reason)) BETWEEN 1 AND 500))
);
CREATE TRIGGER pharmacy_visit_episodes_patient_match_insert BEFORE INSERT ON pharmacy_visit_episodes
WHEN (SELECT patient_id FROM visits WHERE visit_id = NEW.visit_id) IS NOT NEW.patient_id
BEGIN SELECT RAISE(ABORT, 'patient_mismatch'); END;
CREATE TRIGGER pharmacy_visit_episodes_patient_match_update BEFORE UPDATE ON pharmacy_visit_episodes
WHEN (SELECT patient_id FROM visits WHERE visit_id = NEW.visit_id) IS NOT NEW.patient_id
BEGIN SELECT RAISE(ABORT, 'patient_mismatch'); END;

CREATE TABLE pharmacy_episode_events (
  event_id INTEGER PRIMARY KEY,
  episode_id INTEGER NOT NULL REFERENCES pharmacy_visit_episodes(episode_id),
  from_phase TEXT CHECK (from_phase IS NULL OR from_phase IN ('planned', 'departed', 'onsite', 'visit_finished', 'blocked', 'cancelled')),
  to_phase TEXT NOT NULL CHECK (to_phase IN ('planned', 'departed', 'onsite', 'visit_finished', 'blocked', 'cancelled')),
  reason TEXT NOT NULL DEFAULT '' CHECK (length(reason) <= 500),
  actor_staff_id INTEGER REFERENCES staff(staff_id),
  at REAL NOT NULL
);
CREATE INDEX pharmacy_episode_events_episode ON pharmacy_episode_events(episode_id, event_id);
CREATE TRIGGER pharmacy_episode_events_append_only_update BEFORE UPDATE ON pharmacy_episode_events
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER pharmacy_episode_events_append_only_delete BEFORE DELETE ON pharmacy_episode_events
BEGIN SELECT RAISE(ABORT, 'append_only'); END;

CREATE TABLE pharmacy_work_items (
  work_item_id INTEGER PRIMARY KEY,
  episode_id INTEGER NOT NULL REFERENCES pharmacy_visit_episodes(episode_id),
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  kind TEXT NOT NULL CHECK (kind IN ('entry', 'packaging', 'audit', 'stapling', 'set', 'delivery', 'drug_history',
                                     'report', 'plan_review', 'dispensing_exception', 'remaining_medication')),
  title TEXT NOT NULL CHECK (length(trim(title)) BETWEEN 1 AND 100),
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'in_progress', 'blocked', 'done', 'cancelled')),
  priority TEXT NOT NULL DEFAULT 'normal' CHECK (priority IN ('normal', 'high', 'urgent')),
  assignee_staff_id INTEGER REFERENCES staff(staff_id),
  due_date TEXT CHECK (due_date IS NULL OR date(due_date) IS due_date),
  blocked_reason TEXT CHECK (blocked_reason IS NULL OR length(blocked_reason) <= 500),
  completed_by INTEGER REFERENCES staff(staff_id),
  completed_at REAL,
  version INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  CHECK (status != 'blocked' OR (blocked_reason IS NOT NULL AND length(trim(blocked_reason)) BETWEEN 1 AND 500)),
  CHECK (status != 'done' OR (completed_by IS NOT NULL AND completed_at IS NOT NULL))
);
CREATE INDEX pharmacy_work_items_patient ON pharmacy_work_items(patient_id, status, due_date);
CREATE INDEX pharmacy_work_items_episode ON pharmacy_work_items(episode_id, kind, status);
CREATE INDEX pharmacy_work_items_assignee ON pharmacy_work_items(assignee_staff_id, status, due_date);
CREATE TRIGGER pharmacy_work_items_patient_match_insert BEFORE INSERT ON pharmacy_work_items
WHEN (SELECT patient_id FROM pharmacy_visit_episodes WHERE episode_id = NEW.episode_id) IS NOT NEW.patient_id
BEGIN SELECT RAISE(ABORT, 'patient_mismatch'); END;
CREATE TRIGGER pharmacy_work_items_patient_match_update BEFORE UPDATE ON pharmacy_work_items
WHEN (SELECT patient_id FROM pharmacy_visit_episodes WHERE episode_id = NEW.episode_id) IS NOT NEW.patient_id
BEGIN SELECT RAISE(ABORT, 'patient_mismatch'); END;
