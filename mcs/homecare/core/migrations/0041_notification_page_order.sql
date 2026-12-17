-- Newest first, including read items. Keep the unread counters on the smaller partial index.
DROP INDEX staff_notifications_inbox;
CREATE INDEX staff_notifications_inbox
  ON staff_notifications(recipient_staff_id, dismissed_at, notification_id DESC);

DROP INDEX staff_notifications_unread;
-- Explicit null keys keep older planners on the small index even before ANALYZE.
CREATE INDEX staff_notifications_unread
  ON staff_notifications(recipient_staff_id, dismissed_at, read_at, notification_id DESC,
                         snoozed_until, project_id, category, severity)
  WHERE read_at IS NULL AND dismissed_at IS NULL;

-- The snoozed view includes all active reminders, even if an older row carries a read timestamp.
DROP INDEX staff_notifications_snooze;
CREATE INDEX staff_notifications_snooze
  ON staff_notifications(recipient_staff_id, snoozed_until)
  WHERE dismissed_at IS NULL AND snoozed_until IS NOT NULL;
