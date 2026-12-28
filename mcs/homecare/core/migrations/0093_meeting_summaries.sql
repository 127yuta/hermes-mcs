-- 会議録音の文字記録から作った要約（kind='summary'）と、長い会議を分割して処理した途中の結果（kind='part'）。
-- 文字記録から作り直せる派生の表で、文字記録の本文と同じく遠隔バックアップには含めない。
CREATE TABLE visit_transcript_meeting_summaries (
  meeting_id INTEGER NOT NULL REFERENCES patient_meetings(meeting_id),
  kind TEXT NOT NULL CHECK (kind IN ('summary', 'part')),
  part_key TEXT NOT NULL CHECK ((kind = 'summary') = (part_key = '') AND length(part_key) IN (0, 64)),
  source TEXT NOT NULL,
  value_json TEXT NOT NULL CHECK (json_valid(value_json)),
  incomplete INTEGER NOT NULL CHECK (incomplete IN (0, 1)),
  created_by INTEGER REFERENCES staff(staff_id),
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  PRIMARY KEY (meeting_id, kind, part_key)
) WITHOUT ROWID;
