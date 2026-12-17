-- Keep the first known chart with the original post, including while its
-- body is incomplete. Older events have no such evidence and stay NULL.
ALTER TABLE pharmacy_cooperation_events ADD COLUMN source_karte_id INTEGER
    CHECK (source_karte_id IS NULL OR source_karte_id > 0);
ALTER TABLE pharmacy_cooperation_pending_messages ADD COLUMN source_karte_id INTEGER
    CHECK (source_karte_id IS NULL OR source_karte_id > 0);
CREATE INDEX coop_pending_retry ON pharmacy_cooperation_pending_messages(last_seen_at,message_id);

CREATE TRIGGER coop_event_source_chart_immutable
BEFORE UPDATE OF source_karte_id ON pharmacy_cooperation_events
WHEN NEW.source_karte_id IS NOT OLD.source_karte_id
BEGIN SELECT RAISE(ABORT, 'append_only'); END;

-- A reply and its parent must be eligible for the same chart. Incompatible
-- evidence stays visible in the unresolved list, outside the automatic queue.
CREATE INDEX coop_waiting_by_room ON pharmacy_cooperation_events(project_id,message_id)
    WHERE match_state='unlinked' AND patient_id IS NULL;

CREATE VIEW pharmacy_cooperation_waiting_events AS
    SELECT e.event_id,e.project_id,e.message_id,e.parent_id,e.sender_id,e.posted_at,e.parsed_json,
           COALESCE(e.source_karte_id,parent.source_karte_id) AS required_chart,
           parent.patient_id AS parent_patient_id
      FROM pharmacy_cooperation_events e
      LEFT JOIN pharmacy_cooperation_events parent
        ON parent.project_id=e.project_id AND parent.message_id=e.parent_id
     WHERE e.match_state='unlinked' AND e.patient_id IS NULL
       AND (parent.source_karte_id IS NULL OR e.source_karte_id IS NULL
            OR parent.source_karte_id=e.source_karte_id);
