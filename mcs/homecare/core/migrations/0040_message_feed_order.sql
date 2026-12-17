-- Preserve the parent lookup and order the feed exactly as its page cursor.
DROP INDEX tenant_messages_feed;
CREATE INDEX tenant_messages_feed ON tenant_messages(
  archived_at, parent_id, pinned DESC,
  (needs_resolution=1 AND resolved_at IS NULL) DESC, updated_at DESC, message_id DESC
);
