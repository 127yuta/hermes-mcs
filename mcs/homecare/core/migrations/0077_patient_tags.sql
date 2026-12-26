-- 患者のタグ（#645）。事業所が決める短い印の一覧と、患者との対応。
-- visibility が visit_sheet_only のタグは訪問票だけに出す。一覧・予定・帳票・地図の読取りはサーバー側で落とす。
-- 足した後に出す範囲は変えられない（付いている患者の印が急に広い画面へ出ないようにするため）。
CREATE TABLE tags (
  tag_id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE CHECK (length(name) BETWEEN 1 AND 12),
  category TEXT NOT NULL CHECK (category IN ('safety', 'access', 'contact', 'other')),
  visibility TEXT NOT NULL CHECK (visibility IN ('everywhere', 'visit_sheet_only')),
  active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
  version INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
INSERT INTO tags(name, category, visibility, created_at, updated_at)
  SELECT column1, column2, column3, CAST(strftime('%s', 'now') AS REAL), CAST(strftime('%s', 'now') AS REAL)
  FROM (VALUES
    ('鍵・入り方', 'access', 'visit_sheet_only'),
    ('家族への連絡', 'contact', 'everywhere'),
    ('薬の渡し方・置き場所', 'other', 'everywhere'),
    ('集金・支払い', 'other', 'everywhere'));
-- 外した行も残す。付いている組は1つだけ。
CREATE TABLE patient_tags (
  patient_tag_id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  tag_id INTEGER NOT NULL REFERENCES tags(tag_id),
  added_by INTEGER NOT NULL REFERENCES staff(staff_id),
  added_at REAL NOT NULL,
  removed_by INTEGER REFERENCES staff(staff_id),
  removed_at REAL,
  CHECK ((removed_by IS NULL) = (removed_at IS NULL))
);
CREATE UNIQUE INDEX patient_tags_current ON patient_tags(patient_id, tag_id) WHERE removed_at IS NULL;
-- 開始日・終了日は任意。開始日が NULL のときは、画面で初回の実施の訪問日を開始日として示す。
ALTER TABLE patients ADD COLUMN care_started_on TEXT CHECK (date(care_started_on) IS care_started_on);
ALTER TABLE patients ADD COLUMN care_ended_on TEXT CHECK (date(care_ended_on) IS care_ended_on);
