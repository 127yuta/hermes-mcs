-- A first completion may move a contributor's end into the final visit's day.
-- Compare distinct visits exactly as for a new handover. An unknown order needs a new decision.
CREATE VIEW pharmacy_onsite_unordered_checks AS
SELECT link.mark_id, prior.visit_id, prior.version
FROM pharmacy_onsite_mark_checks link
JOIN pharmacy_onsite_checks c USING(check_id)
JOIN visit_carryover_marks m ON m.mark_id=link.mark_id
JOIN visits prior ON prior.visit_id=c.visit_id
JOIN visits target ON target.visit_id=m.visit_id
WHERE prior.visit_id!=target.visit_id AND NOT (
    prior.status!='cancelled' AND target.status!='cancelled' AND (
      date(prior.visit_date,'+'||COALESCE(prior.actual_end_next_day,0)||' day') < target.visit_date
      OR (date(prior.visit_date,'+'||COALESCE(prior.actual_end_next_day,0)||' day')=target.visit_date
          AND prior.status='done' AND target.status='done'
          AND prior.actual_end_time IS NOT NULL AND prior.actual_end_time < '24:00'
          AND target.actual_start_time IS NOT NULL AND target.actual_start_time < '24:00'
          AND prior.actual_end_time < target.actual_start_time)));

INSERT OR IGNORE INTO visit_carryover_rechecks(mark_id,visit_id,visit_version,reason)
SELECT mark_id,visit_id,version,'corrected' FROM pharmacy_onsite_unordered_checks;

CREATE TRIGGER pharmacy_onsite_initial_overnight AFTER UPDATE OF actual_end_next_day ON visits
WHEN COALESCE(OLD.actual_end_next_day,0)=0 AND NEW.actual_end_next_day=1
BEGIN
    INSERT OR IGNORE INTO visit_carryover_rechecks(mark_id,visit_id,visit_version,reason)
    SELECT mark_id,visit_id,version,'corrected' FROM pharmacy_onsite_unordered_checks
    WHERE visit_id=NEW.visit_id;
END;
