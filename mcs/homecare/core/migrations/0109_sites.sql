-- 拠点（店舗）の台帳（#657）。表と列を足すだけ。既存の行の拠点は空（＝事業所全体）のまま。
-- 拠点を1つも登録していない台帳は今までどおりに動く。出発地の既定は移行では作らない（設定ファイルの外）。
CREATE TABLE sites (
  site_id INTEGER PRIMARY KEY,
  name TEXT NOT NULL CHECK (length(trim(name)) BETWEEN 1 AND 100),
  address TEXT NOT NULL DEFAULT '' CHECK (length(address) <= 200),
  note TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 200),
  active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
  version INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
-- 職員の所属は複数可。患者の担当拠点は1つ（空なら事業所全体）。
CREATE TABLE staff_sites (
  staff_id INTEGER NOT NULL REFERENCES staff(staff_id),
  site_id INTEGER NOT NULL REFERENCES sites(site_id),
  PRIMARY KEY (staff_id, site_id)
);
CREATE TABLE patient_sites (
  patient_id INTEGER PRIMARY KEY REFERENCES patients(patient_id),
  site_id INTEGER NOT NULL REFERENCES sites(site_id)
);
