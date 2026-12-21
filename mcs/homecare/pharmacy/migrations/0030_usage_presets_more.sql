-- #1097: six more general usages the pharmacist asked for, added after the 22 first rows of 0025.
-- One way: a ledger with this migration is refused by the code before it; going back means restoring a backup.
-- Only new rows: nothing existing is rewritten, and a usage the office already keeps under another number stays.
-- An office may already use the wished number (23-28): the row then takes the smallest free number 1-999
-- outside 23-28, so one collision never shifts the other rows off their wished numbers. Removed rows count as
-- taken, since a number stays unique among them. One statement per row, so each sees the last.
-- If every number is taken the row is left out rather than failing the upgrade. A new row goes last in the order.
-- Like 0025: no patient, drug or office data, no staff made them, timings are sorted keys.

INSERT INTO pharmacy_usage_presets(number, text, reading, line_kind, timings, per_day, interval_days, sort_order,
                                   created_at, updated_at)
  WITH RECURSIVE free(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM free WHERE n < 999)
  SELECT chosen, '呼吸困難時', 'こきゅうこんなんじ', 'prn', '[]', NULL, NULL,
         (SELECT COALESCE(MAX(sort_order), 0) + 1 FROM pharmacy_usage_presets),
         CAST(strftime('%s', 'now') AS REAL), CAST(strftime('%s', 'now') AS REAL)
  FROM (SELECT CASE WHEN NOT EXISTS (SELECT 1 FROM pharmacy_usage_presets WHERE number = 23) THEN 23
                    ELSE (SELECT MIN(n) FROM free WHERE n NOT IN (SELECT number FROM pharmacy_usage_presets) AND n NOT BETWEEN 23 AND 28) END AS chosen)
  WHERE chosen IS NOT NULL;

INSERT INTO pharmacy_usage_presets(number, text, reading, line_kind, timings, per_day, interval_days, sort_order,
                                   created_at, updated_at)
  WITH RECURSIVE free(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM free WHERE n < 999)
  SELECT chosen, '嘔気時', 'おうきじ', 'prn', '[]', NULL, NULL,
         (SELECT COALESCE(MAX(sort_order), 0) + 1 FROM pharmacy_usage_presets),
         CAST(strftime('%s', 'now') AS REAL), CAST(strftime('%s', 'now') AS REAL)
  FROM (SELECT CASE WHEN NOT EXISTS (SELECT 1 FROM pharmacy_usage_presets WHERE number = 24) THEN 24
                    ELSE (SELECT MIN(n) FROM free WHERE n NOT IN (SELECT number FROM pharmacy_usage_presets) AND n NOT BETWEEN 23 AND 28) END AS chosen)
  WHERE chosen IS NOT NULL;

INSERT INTO pharmacy_usage_presets(number, text, reading, line_kind, timings, per_day, interval_days, sort_order,
                                   created_at, updated_at)
  WITH RECURSIVE free(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM free WHERE n < 999)
  SELECT chosen, '不穏時', 'ふおんじ', 'prn', '[]', NULL, NULL,
         (SELECT COALESCE(MAX(sort_order), 0) + 1 FROM pharmacy_usage_presets),
         CAST(strftime('%s', 'now') AS REAL), CAST(strftime('%s', 'now') AS REAL)
  FROM (SELECT CASE WHEN NOT EXISTS (SELECT 1 FROM pharmacy_usage_presets WHERE number = 25) THEN 25
                    ELSE (SELECT MIN(n) FROM free WHERE n NOT IN (SELECT number FROM pharmacy_usage_presets) AND n NOT BETWEEN 23 AND 28) END AS chosen)
  WHERE chosen IS NOT NULL;

INSERT INTO pharmacy_usage_presets(number, text, reading, line_kind, timings, per_day, interval_days, sort_order,
                                   created_at, updated_at)
  WITH RECURSIVE free(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM free WHERE n < 999)
  SELECT chosen, '1日2回 朝食後と就寝前', 'ちょうしょくごとしゅうしんぜん', 'regular', '["bedtime", "morning"]', 2, NULL,
         (SELECT COALESCE(MAX(sort_order), 0) + 1 FROM pharmacy_usage_presets),
         CAST(strftime('%s', 'now') AS REAL), CAST(strftime('%s', 'now') AS REAL)
  FROM (SELECT CASE WHEN NOT EXISTS (SELECT 1 FROM pharmacy_usage_presets WHERE number = 26) THEN 26
                    ELSE (SELECT MIN(n) FROM free WHERE n NOT IN (SELECT number FROM pharmacy_usage_presets) AND n NOT BETWEEN 23 AND 28) END AS chosen)
  WHERE chosen IS NOT NULL;

INSERT INTO pharmacy_usage_presets(number, text, reading, line_kind, timings, per_day, interval_days, sort_order,
                                   created_at, updated_at)
  WITH RECURSIVE free(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM free WHERE n < 999)
  SELECT chosen, '12時間ごと', 'じゅうにじかんごと', 'regular', '[]', 2, NULL,
         (SELECT COALESCE(MAX(sort_order), 0) + 1 FROM pharmacy_usage_presets),
         CAST(strftime('%s', 'now') AS REAL), CAST(strftime('%s', 'now') AS REAL)
  FROM (SELECT CASE WHEN NOT EXISTS (SELECT 1 FROM pharmacy_usage_presets WHERE number = 27) THEN 27
                    ELSE (SELECT MIN(n) FROM free WHERE n NOT IN (SELECT number FROM pharmacy_usage_presets) AND n NOT BETWEEN 23 AND 28) END AS chosen)
  WHERE chosen IS NOT NULL;

INSERT INTO pharmacy_usage_presets(number, text, reading, line_kind, timings, per_day, interval_days, sort_order,
                                   created_at, updated_at)
  WITH RECURSIVE free(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM free WHERE n < 999)
  SELECT chosen, '3日ごとに貼り替え', 'みっかごとにはりかえ', 'topical', '[]', NULL, 3,
         (SELECT COALESCE(MAX(sort_order), 0) + 1 FROM pharmacy_usage_presets),
         CAST(strftime('%s', 'now') AS REAL), CAST(strftime('%s', 'now') AS REAL)
  FROM (SELECT CASE WHEN NOT EXISTS (SELECT 1 FROM pharmacy_usage_presets WHERE number = 28) THEN 28
                    ELSE (SELECT MIN(n) FROM free WHERE n NOT IN (SELECT number FROM pharmacy_usage_presets) AND n NOT BETWEEN 23 AND 28) END AS chosen)
  WHERE chosen IS NOT NULL;
