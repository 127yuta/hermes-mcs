-- Keep the versions that the operator reviewed. Older marks had no such evidence.
ALTER TABLE visit_carryover_marks ADD COLUMN source_version INTEGER CHECK(source_version>0);
ALTER TABLE visit_carryover_marks ADD COLUMN visit_version INTEGER CHECK(visit_version>0);
CREATE INDEX visit_carryover_marks_visit ON visit_carryover_marks(visit_id);
CREATE INDEX visit_carryovers_source ON visit_carryovers(from_visit_id);
CREATE TABLE visit_carryover_rechecks (
  mark_id INTEGER PRIMARY KEY REFERENCES visit_carryover_marks(mark_id),
  visit_id INTEGER NOT NULL REFERENCES visits(visit_id),
  visit_version INTEGER NOT NULL CHECK(visit_version>0),
  reason TEXT NOT NULL CHECK(reason IN ('legacy_order','corrected'))
);
CREATE TRIGGER visit_carryover_rechecks_append_only_update BEFORE UPDATE ON visit_carryover_rechecks
BEGIN SELECT RAISE(ABORT,'append_only'); END;
CREATE TRIGGER visit_carryover_rechecks_append_only_delete BEFORE DELETE ON visit_carryover_rechecks
BEGIN SELECT RAISE(ABORT,'append_only'); END;

-- The earlier same-day rule could rely on a plan. Today's actual times cannot prove the original order.
INSERT INTO visit_carryover_rechecks(mark_id,visit_id,visit_version,reason)
SELECT m.mark_id,t.visit_id,t.version,'legacy_order'
FROM visit_carryover_marks m JOIN visit_carryovers c USING(carryover_id)
JOIN visits s ON s.visit_id=c.from_visit_id JOIN visits t ON t.visit_id=m.visit_id
WHERE m.action!='withdrawn' AND (s.visit_date>=t.visit_date OR s.status='cancelled' OR t.status='cancelled'
  OR (s.actual_end_next_day=1 AND date(s.visit_date,'+1 day')>=t.visit_date));

-- One irreversible annotation per mark, even if a corrected time is later changed back.
-- Initial completion of a later-day plan and unrelated note edits do not undo a decision.
CREATE TRIGGER visits_carryover_recheck AFTER UPDATE OF
  visit_date,status,actual_start_time,actual_end_time,actual_end_next_day ON visits
WHEN OLD.visit_date!=NEW.visit_date
  OR (OLD.status!=NEW.status AND (OLD.status='done' OR NEW.status='cancelled'))
  OR (OLD.actual_start_time IS NOT NEW.actual_start_time AND OLD.actual_start_time IS NOT NULL)
  OR (OLD.actual_end_time IS NOT NEW.actual_end_time AND OLD.actual_end_time IS NOT NULL)
  OR COALESCE(OLD.actual_end_next_day,0)!=COALESCE(NEW.actual_end_next_day,0)
BEGIN
  INSERT OR IGNORE INTO visit_carryover_rechecks(mark_id,visit_id,visit_version,reason)
  SELECT m.mark_id,NEW.visit_id,NEW.version,'corrected' FROM visit_carryover_marks m
  WHERE m.action!='withdrawn' AND (m.visit_id=NEW.visit_id OR m.carryover_id IN (
    SELECT carryover_id FROM visit_carryovers WHERE from_visit_id=NEW.visit_id));
END;

-- All downstream consumers see the same current decision. The original remains in the history.
CREATE VIEW visit_carryover_results AS
SELECT m.mark_id,m.carryover_id,m.visit_id,
       CASE WHEN r.mark_id IS NULL THEN m.action END AS action,
       CASE WHEN r.mark_id IS NULL THEN m.note END AS note,
       CASE WHEN r.mark_id IS NULL THEN m.mark_id ELSE -m.mark_id END AS mark_version,
       r.reason AS recheck
FROM visit_carryover_marks m LEFT JOIN visit_carryover_rechecks r USING(mark_id);
