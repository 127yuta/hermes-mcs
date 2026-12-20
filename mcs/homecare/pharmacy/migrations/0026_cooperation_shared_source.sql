-- Retain positive evidence of a shared source even when the room later becomes personal.
-- Existing events have no such evidence. Their original match and retry rules stay intact.
ALTER TABLE pharmacy_cooperation_events ADD COLUMN source_shared INTEGER NOT NULL DEFAULT 0
    CHECK (source_shared IN (0,1));
ALTER TABLE pharmacy_cooperation_pending_messages ADD COLUMN source_shared INTEGER NOT NULL DEFAULT 0
    CHECK (source_shared IN (0,1));

CREATE TRIGGER coop_event_shared_source_immutable
BEFORE UPDATE OF source_shared ON pharmacy_cooperation_events
WHEN NEW.source_shared IS NOT OLD.source_shared
BEGIN SELECT RAISE(ABORT, 'append_only'); END;

DROP VIEW pharmacy_cooperation_waiting_events;
CREATE VIEW pharmacy_cooperation_waiting_events AS
    SELECT e.event_id,e.project_id,e.message_id,e.parent_id,e.sender_id,e.posted_at,e.parsed_json,
           COALESCE(e.source_karte_id,parent.source_karte_id) AS required_chart,
           parent.patient_id AS parent_patient_id
      FROM pharmacy_cooperation_events e
      LEFT JOIN pharmacy_cooperation_events parent
        ON parent.project_id=e.project_id AND parent.message_id=e.parent_id
     WHERE e.match_state='unlinked' AND e.patient_id IS NULL
       AND e.source_shared=0 AND COALESCE(parent.source_shared,0)=0
       AND (parent.source_karte_id IS NULL OR e.source_karte_id IS NULL
            OR parent.source_karte_id=e.source_karte_id);
