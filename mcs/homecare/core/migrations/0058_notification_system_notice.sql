-- Allow care-board announcements ('system_notice' category) in staff_notifications.
CREATE TABLE staff_notifications_next (
  notification_id INTEGER PRIMARY KEY,
  recipient_staff_id INTEGER NOT NULL REFERENCES staff(staff_id),
  category TEXT NOT NULL CHECK (category IN (
    'mcs_post', 'mcs_urgent', 'message', 'mention',
    'task_assigned', 'task_updated', 'task_overdue', 'task_completed', 'handover',
    'system_alert', 'system_notice'
  )),
  severity TEXT NOT NULL DEFAULT 'normal' CHECK (severity IN ('info', 'normal', 'important', 'urgent')),
  title TEXT NOT NULL CHECK (length(trim(title)) BETWEEN 1 AND 160),
  summary TEXT NOT NULL DEFAULT '' CHECK (length(summary) <= 400),
  os_title TEXT NOT NULL CHECK (length(trim(os_title)) BETWEEN 1 AND 80),
  entity_type TEXT NOT NULL CHECK (entity_type IN ('mcs_message', 'tenant_message', 'tenant_task', 'patient', 'system')),
  entity_id INTEGER NOT NULL,
  patient_id INTEGER REFERENCES patients(patient_id),
  project_id INTEGER CHECK (project_id IS NULL OR project_id > 0),
  mcs_message_id INTEGER CHECK (mcs_message_id IS NULL OR mcs_message_id > 0),
  actor_staff_id INTEGER REFERENCES staff(staff_id),
  dedupe_key TEXT NOT NULL CHECK (length(trim(dedupe_key)) BETWEEN 1 AND 200),
  snoozed_until REAL,
  snooze_alerted_at REAL,
  created_at REAL NOT NULL,
  read_at REAL,
  dismissed_at REAL,
  UNIQUE (recipient_staff_id, dedupe_key)
);

INSERT INTO staff_notifications_next(
  notification_id, recipient_staff_id, category, severity, title, summary, os_title,
  entity_type, entity_id, patient_id, project_id, mcs_message_id, actor_staff_id,
  dedupe_key, snoozed_until, snooze_alerted_at, created_at, read_at, dismissed_at
)
SELECT
  notification_id, recipient_staff_id, category, severity, title, summary, os_title,
  entity_type, entity_id, patient_id, project_id, mcs_message_id, actor_staff_id,
  dedupe_key, snoozed_until, snooze_alerted_at, created_at, read_at, dismissed_at
FROM staff_notifications;

DROP TABLE staff_notifications;
ALTER TABLE staff_notifications_next RENAME TO staff_notifications;

CREATE INDEX staff_notifications_inbox
  ON staff_notifications(recipient_staff_id, dismissed_at, notification_id DESC);

CREATE INDEX staff_notifications_unread
  ON staff_notifications(recipient_staff_id, dismissed_at, read_at, notification_id DESC,
                         snoozed_until, project_id, category, severity)
  WHERE read_at IS NULL AND dismissed_at IS NULL;

CREATE INDEX staff_notifications_snooze
  ON staff_notifications(recipient_staff_id, snoozed_until)
  WHERE dismissed_at IS NULL AND snoozed_until IS NOT NULL;

CREATE INDEX staff_notifications_repeat_scan
  ON staff_notifications(category, entity_type, created_at);
CREATE INDEX staff_notifications_repeat_message
  ON staff_notifications(category, entity_type, mcs_message_id);
