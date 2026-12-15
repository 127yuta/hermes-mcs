-- Message identity, thread parent and acquisition cursor of imported cooperative-pharmacy posts.
ALTER TABLE pharmacy_cooperation_events ADD COLUMN parent_id INTEGER CHECK (parent_id IS NULL OR parent_id > 0);
ALTER TABLE pharmacy_cooperation_events ADD COLUMN sender_id INTEGER CHECK (sender_id IS NULL OR sender_id > 0);
ALTER TABLE pharmacy_cooperation_import_state ADD COLUMN last_acquisition_seq INTEGER NOT NULL DEFAULT 0;
ALTER TABLE pharmacy_cooperation_import_state ADD COLUMN legacy_message_id INTEGER NOT NULL DEFAULT 0;
DROP TRIGGER coop_events_append_only_update;
CREATE TRIGGER coop_events_append_only_update BEFORE UPDATE ON pharmacy_cooperation_events
WHEN NEW.project_id IS NOT OLD.project_id
  OR NEW.message_id IS NOT OLD.message_id
  OR NEW.parent_id IS NOT OLD.parent_id
  OR NEW.sender_id IS NOT OLD.sender_id
  OR NEW.template_no IS NOT OLD.template_no
  OR NEW.event_kind IS NOT OLD.event_kind
  OR NEW.sender_name IS NOT OLD.sender_name
  OR NEW.organization IS NOT OLD.organization
  OR NEW.posted_at IS NOT OLD.posted_at
  OR NEW.posted_at_ts IS NOT OLD.posted_at_ts
  OR NEW.body_text IS NOT OLD.body_text
  OR NEW.parsed_json IS NOT OLD.parsed_json
  OR NEW.imported_at IS NOT OLD.imported_at
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
