-- #1084: the office's numbered usage presets, offered as candidates in a prescription line's usage field.
-- One way: a ledger with this migration is refused by the code before it; going back means restoring a backup.
-- Only a new table and its first rows: nothing existing is rewritten. Removing keeps the row (active 0).
CREATE TABLE pharmacy_usage_presets (
  preset_id INTEGER PRIMARY KEY,
  -- The office's own number, typed to call the preset; unique among removed rows too.
  number INTEGER NOT NULL UNIQUE CHECK (number BETWEEN 1 AND 999),
  text TEXT NOT NULL CHECK (length(trim(text)) BETWEEN 1 AND 100),
  reading TEXT NOT NULL DEFAULT '' CHECK (length(reading) <= 40),
  line_kind TEXT NOT NULL DEFAULT '',
  timings TEXT NOT NULL DEFAULT '[]' CHECK (substr(timings, 1, 1) = '['),
  per_day INTEGER CHECK (per_day IS NULL OR per_day BETWEEN 1 AND 24),
  interval_days INTEGER CHECK (interval_days IS NULL OR interval_days BETWEEN 1 AND 31),
  sort_order INTEGER NOT NULL,
  active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
  version INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  created_by INTEGER REFERENCES staff(staff_id),
  updated_by INTEGER REFERENCES staff(staff_id)
);

-- General usage wording only, the same in any pharmacy: no patient, drug or office data. No staff made them,
-- so created_by and updated_by stay NULL. The breakdown is what the screen fills; timings are sorted keys.
INSERT INTO pharmacy_usage_presets(number, text, reading, line_kind, timings, per_day, interval_days, sort_order,
                                   created_at, updated_at)
  SELECT column1, column2, column3, column4, column5, column6, column7, column1,
         CAST(strftime('%s', 'now') AS REAL), CAST(strftime('%s', 'now') AS REAL)
  FROM (VALUES
    (1, '1日1回 朝食後', 'ちょうしょくご', 'regular', '["morning"]', 1, NULL),
    (2, '1日1回 昼食後', 'ちゅうしょくご', 'regular', '["noon"]', 1, NULL),
    (3, '1日1回 夕食後', 'ゆうしょくご', 'regular', '["evening"]', 1, NULL),
    (4, '1日1回 就寝前', 'しゅうしんぜん', 'regular', '["bedtime"]', 1, NULL),
    (5, '1日1回 起床時', 'きしょうじ', 'regular', '["waking"]', 1, NULL),
    (6, '1日1回 朝食前', 'ちょうしょくぜん', 'regular', '["morning"]', 1, NULL),
    (7, '1日2回 朝夕食後', 'ちょうゆうしょくご', 'regular', '["evening", "morning"]', 2, NULL),
    (8, '1日2回 朝夕食前', 'ちょうゆうしょくぜん', 'regular', '["evening", "morning"]', 2, NULL),
    (9, '1日3回 毎食後', 'まいしょくご', 'regular', '["evening", "morning", "noon"]', 3, NULL),
    (10, '1日3回 毎食前', 'まいしょくぜん', 'regular', '["evening", "morning", "noon"]', 3, NULL),
    (11, '1日3回 毎食直前', 'まいしょくちょくぜん', 'regular', '["evening", "morning", "noon"]', 3, NULL),
    (12, '1日3回 食間', 'しょっかん', 'regular', '[]', 3, NULL),
    (13, '1日4回 毎食後と就寝前', 'まいしょくごとしゅうしんぜん', 'regular', '["bedtime", "evening", "morning", "noon"]', 4, NULL),
    (14, '隔日 朝食後', 'かくじつ', 'regular', '["morning"]', NULL, 2),
    (15, '週1回 朝食後', 'しゅういっかい', 'regular', '["morning"]', NULL, 7),
    (16, '疼痛時', 'とうつうじ', 'prn', '[]', NULL, NULL),
    (17, '不眠時', 'ふみんじ', 'prn', '[]', NULL, NULL),
    (18, '便秘時', 'べんぴじ', 'prn', '[]', NULL, NULL),
    (19, '発熱時', 'はつねつじ', 'prn', '[]', NULL, NULL),
    (20, '1日1回 貼付', 'ちょうふ', 'topical', '[]', 1, NULL),
    (21, '1日数回 患部に塗布', 'とふ', 'topical', '[]', NULL, NULL),
    (22, '1日4回 点眼', 'てんがん', 'topical', '[]', 4, NULL));
