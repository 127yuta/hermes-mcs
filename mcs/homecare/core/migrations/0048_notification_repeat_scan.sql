-- Re-notification scans category/entity rows by delivery time independently of the recipient inbox indexes.
CREATE INDEX staff_notifications_repeat_scan
  ON staff_notifications(category, entity_type, created_at);
CREATE INDEX staff_notifications_repeat_message
  ON staff_notifications(category, entity_type, mcs_message_id);
