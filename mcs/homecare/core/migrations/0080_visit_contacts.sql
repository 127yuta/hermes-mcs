-- 連絡がどの訪問の何日・何時・誰についてのものだったか（#1205）。連絡1件に訪問1件で、施設の巡回への1回の連絡は
-- 訪問ごとの行に分け、同じ連絡の最初の行を call_id に持つ。日付・時刻・担当は連絡した時点の予定の控えで、
-- 訪問の状態は今の予定と比べて読むたびに求める。連絡済みの印は visits.time_confirmed だけに持つ。
CREATE TABLE contact_log_visits (
  contact_id INTEGER PRIMARY KEY REFERENCES contact_logs(contact_id),
  visit_id INTEGER NOT NULL REFERENCES visits(visit_id),
  call_id INTEGER NOT NULL REFERENCES contact_logs(contact_id),
  visit_date TEXT NOT NULL CHECK (length(visit_date) = 10),
  start_time TEXT,
  staff_id INTEGER REFERENCES staff(staff_id),
  CHECK (call_id <= contact_id)
);
CREATE INDEX contact_log_visits_visit ON contact_log_visits(visit_id, contact_id);
CREATE INDEX contact_log_visits_call ON contact_log_visits(call_id);
CREATE TRIGGER contact_log_visits_append_only_update BEFORE UPDATE ON contact_log_visits
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER contact_log_visits_append_only_delete BEFORE DELETE ON contact_log_visits
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
