-- 申し送り全体の確認に用いた各使用回を、実際に採用した確認記録に限って残す。
CREATE TABLE pharmacy_onsite_mark_checks (
    mark_id INTEGER NOT NULL REFERENCES visit_carryover_marks(mark_id),
    check_id INTEGER NOT NULL REFERENCES pharmacy_onsite_checks(check_id),
    PRIMARY KEY(mark_id,check_id)
);
CREATE INDEX pharmacy_onsite_mark_checks_check ON pharmacy_onsite_mark_checks(check_id);
CREATE TRIGGER pharmacy_onsite_mark_checks_links BEFORE INSERT ON pharmacy_onsite_mark_checks
WHEN NOT EXISTS (
    SELECT 1 FROM visit_carryover_marks m JOIN pharmacy_onsite_checks c USING(carryover_id)
    WHERE m.mark_id=NEW.mark_id AND m.action='checked' AND c.check_id=NEW.check_id
        AND c.source_kind='carryover' AND c.action='checked')
BEGIN SELECT RAISE(ABORT,'invalid_check'); END;
CREATE TRIGGER pharmacy_onsite_mark_checks_no_update BEFORE UPDATE ON pharmacy_onsite_mark_checks
BEGIN SELECT RAISE(ABORT,'append_only'); END;
CREATE TRIGGER pharmacy_onsite_mark_checks_no_delete BEFORE DELETE ON pharmacy_onsite_mark_checks
BEGIN SELECT RAISE(ABORT,'append_only'); END;

-- 旧版の複数範囲の確認は、どの確認を採用したか推定しない。履歴を保持して再確認へ戻す。
INSERT OR IGNORE INTO visit_carryover_rechecks(mark_id,visit_id,visit_version,reason)
SELECT m.mark_id,v.visit_id,v.version,'corrected'
FROM visit_carryover_marks m JOIN visits v USING(visit_id)
JOIN (SELECT carryover_id FROM pharmacy_onsite_checks
      WHERE source_kind='carryover' AND action='checked'
      GROUP BY carryover_id HAVING count(DISTINCT scope_key)>1) old USING(carryover_id)
WHERE m.action='checked';

-- 最後の訪問だけでなく、一部の使用回を確認した訪問の訂正も同じ再確認表に反映する。
CREATE TRIGGER pharmacy_onsite_mark_checks_recheck AFTER UPDATE OF
    visit_date,status,staff_id,kind,actual_start_time,actual_end_time,actual_end_next_day ON visits
WHEN OLD.visit_date!=NEW.visit_date OR OLD.staff_id IS NOT NEW.staff_id OR OLD.kind!=NEW.kind
  OR (OLD.status!=NEW.status AND (OLD.status='done' OR NEW.status='cancelled'))
  OR (OLD.status='done' AND (OLD.actual_start_time IS NOT NEW.actual_start_time
      OR OLD.actual_end_time IS NOT NEW.actual_end_time
      OR COALESCE(OLD.actual_end_next_day,0)!=COALESCE(NEW.actual_end_next_day,0)))
BEGIN
  INSERT OR IGNORE INTO visit_carryover_rechecks(mark_id,visit_id,visit_version,reason)
  SELECT link.mark_id,NEW.visit_id,NEW.version,'corrected'
  FROM pharmacy_onsite_checks c JOIN pharmacy_onsite_mark_checks link USING(check_id)
  WHERE c.patient_id=NEW.patient_id AND c.visit_id=NEW.visit_id;
END;
