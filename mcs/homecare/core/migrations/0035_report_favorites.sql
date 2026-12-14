-- 統計レポートのお気に入り: よく見る集計の見出しを事業所で共有する。端末の保存は使わない。
CREATE TABLE report_favorites (
  section TEXT NOT NULL PRIMARY KEY CHECK (length(section) BETWEEN 1 AND 100),
  actor INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL
);
