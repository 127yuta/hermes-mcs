-- 訪問に同行する職員（#1188）。主の担当は visits.staff_id のままで、訪問の件数は1件と数える。
-- 往診に同行した印（職種モジュールの列）とは別で、ここに入るのは職員の台帳にいる人だけ。
CREATE TABLE visit_staff (
  visit_id INTEGER NOT NULL REFERENCES visits(visit_id),
  staff_id INTEGER NOT NULL REFERENCES staff(staff_id),
  role TEXT NOT NULL DEFAULT '' CHECK (length(role) <= 50),
  PRIMARY KEY (visit_id, staff_id)
);
CREATE INDEX visit_staff_staff ON visit_staff(staff_id);
