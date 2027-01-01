-- 訪問会話の異なる申告の並列比較判断（VA41 #1700）と夜間頓用・症状・変化の時系列照合リンク（VA43 #1702）。
-- いずれも追記専用（APPEND_ONLY）とし、更新・削除をトリガーで禁止する。
CREATE TABLE pharmacy_transcript_claim_resolutions (
  resolution_id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  visit_id INTEGER NOT NULL REFERENCES visits(visit_id),
  drug_name TEXT NOT NULL DEFAULT '' CHECK (length(drug_name) <= 120),
  event_date TEXT NOT NULL DEFAULT '',
  fact_ids_json TEXT NOT NULL CHECK (json_valid(fact_ids_json) AND json_type(fact_ids_json)='array'),
  decision TEXT NOT NULL CHECK (decision IN ('different_claim','same_event','separate_event','deferred')),
  confirm_target TEXT NOT NULL DEFAULT '' CHECK (length(confirm_target) <= 80),
  hold_reason TEXT NOT NULL DEFAULT '' CHECK (length(hold_reason) <= 200),
  operation_id TEXT NOT NULL UNIQUE CHECK (length(operation_id) BETWEEN 8 AND 80),
  version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
  supersedes INTEGER UNIQUE REFERENCES pharmacy_transcript_claim_resolutions(resolution_id),
  actor INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL,
  CHECK ((supersedes IS NULL) = (version = 1)),
  CHECK (json_array_length(fact_ids_json) >= 2)
);
CREATE INDEX pharmacy_transcript_claim_resolutions_patient
  ON pharmacy_transcript_claim_resolutions(patient_id, visit_id, resolution_id);
CREATE TRIGGER pharmacy_transcript_claim_resolutions_append_only_update
BEFORE UPDATE ON pharmacy_transcript_claim_resolutions
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER pharmacy_transcript_claim_resolutions_append_only_delete
BEFORE DELETE ON pharmacy_transcript_claim_resolutions
BEGIN SELECT RAISE(ABORT, 'append_only'); END;

CREATE TABLE pharmacy_transcript_night_links (
  link_id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  visit_id INTEGER NOT NULL REFERENCES visits(visit_id),
  fact_id INTEGER NOT NULL REFERENCES pharmacy_hearing_facts(fact_id),
  category TEXT NOT NULL CHECK (category IN ('order','preparation','usage_report','symptom','evaluation')),
  link_state TEXT NOT NULL CHECK (link_state IN ('linked','repost','deferred','unlinked')),
  event_key TEXT NOT NULL DEFAULT '' CHECK (length(event_key) <= 80),
  drug_name TEXT NOT NULL DEFAULT '' CHECK (length(drug_name) <= 120),
  event_time_text TEXT NOT NULL DEFAULT '' CHECK (length(event_time_text) <= 40),
  time_certainty TEXT NOT NULL DEFAULT 'unknown' CHECK (time_certainty IN ('exact','approximate','unknown')),
  hold_reason TEXT NOT NULL DEFAULT '' CHECK (length(hold_reason) <= 200),
  operation_id TEXT NOT NULL UNIQUE CHECK (length(operation_id) BETWEEN 8 AND 80),
  actor INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL
);
CREATE INDEX pharmacy_transcript_night_links_patient
  ON pharmacy_transcript_night_links(patient_id, visit_id, link_id);
CREATE TRIGGER pharmacy_transcript_night_links_append_only_update
BEFORE UPDATE ON pharmacy_transcript_night_links
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER pharmacy_transcript_night_links_append_only_delete
BEFORE DELETE ON pharmacy_transcript_night_links
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
