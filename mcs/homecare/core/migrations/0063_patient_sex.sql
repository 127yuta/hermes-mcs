-- 患者の性別（#1416 の報告書の見出し）。未登録は NULL のままにし、どちらかに決め込まない。
ALTER TABLE patients ADD COLUMN sex TEXT CHECK (sex IS NULL OR sex IN ('male', 'female'));
