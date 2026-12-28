-- 訪問会話の文字起こしを聞き取り出典（source_kind='transcript'）へ追加し、会話由来の不変台帳を設ける（#1684・#1697・#1698）。
-- pharmacy_hearing_facts は pharmacy_hearing_uses・pharmacy_hearing_indexes 等から参照されるため、
-- core 0071 と同じく defer_foreign_keys=ON で空の新表を改名してから行を戻す。
PRAGMA defer_foreign_keys=ON;
CREATE TABLE pharmacy_hearing_facts_old AS SELECT * FROM pharmacy_hearing_facts;
CREATE TABLE pharmacy_hearing_facts_new (
  fact_id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  visit_id INTEGER NOT NULL REFERENCES visits(visit_id),
  visit_date TEXT NOT NULL,
  visit_version INTEGER NOT NULL CHECK (visit_version>0),
  source_kind TEXT NOT NULL CHECK (source_kind IN ('memo','record','contact','observation','transcript')),
  source_id INTEGER NOT NULL CHECK (source_id>0),
  source_version INTEGER NOT NULL CHECK (source_version>0),
  field TEXT NOT NULL,
  start INTEGER NOT NULL CHECK (start>=0),
  end INTEGER NOT NULL CHECK (end>start),
  source_digest TEXT NOT NULL CHECK (length(source_digest)=64),
  speaker TEXT NOT NULL CHECK (speaker IN ('patient','family','staff','other','unknown')),
  speaker_name TEXT NOT NULL CHECK (length(speaker_name)<=60),
  subject TEXT NOT NULL CHECK (subject IN ('patient','family','staff','other','unknown')),
  subject_name TEXT NOT NULL CHECK (length(subject_name)<=60),
  kind TEXT NOT NULL CHECK (kind IN ('statement','observation','plan','assessment')),
  certainty TEXT NOT NULL CHECK (certainty IN ('direct','reported','unknown')),
  observed_on TEXT NOT NULL,
  starts_on TEXT NOT NULL,
  ends_on TEXT NOT NULL,
  purposes TEXT NOT NULL CHECK (json_valid(purposes) AND json_type(purposes)='array'),
  actor INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL,
  supersedes INTEGER UNIQUE REFERENCES pharmacy_hearing_facts(fact_id),
  supplements INTEGER REFERENCES pharmacy_hearing_facts(fact_id),
  version INTEGER NOT NULL CHECK (version>0),
  withdrawn INTEGER NOT NULL CHECK (withdrawn IN (0,1)),
  reason TEXT NOT NULL CHECK (length(reason)<=200),
  identity_key TEXT NOT NULL UNIQUE CHECK (length(identity_key)=64),
  CHECK ((supersedes IS NULL)=(version=1)),
  CHECK (withdrawn=0 OR supersedes IS NOT NULL),
  CHECK (supersedes IS NULL OR reason<>''),
  CHECK (starts_on='' OR ends_on='' OR ends_on>=starts_on)
);
DROP TRIGGER pharmacy_life_rules_links;
DROP TRIGGER pharmacy_life_exceptions_links;
DROP TABLE pharmacy_hearing_facts;
ALTER TABLE pharmacy_hearing_facts_new RENAME TO pharmacy_hearing_facts;
INSERT INTO pharmacy_hearing_facts(
  fact_id,patient_id,visit_id,visit_date,visit_version,source_kind,source_id,source_version,field,
  start,end,source_digest,speaker,speaker_name,subject,subject_name,kind,certainty,observed_on,
  starts_on,ends_on,purposes,actor,created_at,supersedes,supplements,version,withdrawn,reason,identity_key)
SELECT
  fact_id,patient_id,visit_id,visit_date,visit_version,source_kind,source_id,source_version,field,
  start,end,source_digest,speaker,speaker_name,subject,subject_name,kind,certainty,observed_on,
  starts_on,ends_on,purposes,actor,created_at,supersedes,supplements,version,withdrawn,reason,identity_key
FROM pharmacy_hearing_facts_old
ORDER BY fact_id;
DROP TABLE pharmacy_hearing_facts_old;
CREATE INDEX pharmacy_hearing_facts_visit ON pharmacy_hearing_facts(patient_id,visit_id,fact_id);
CREATE INDEX pharmacy_hearing_facts_origin ON pharmacy_hearing_facts(patient_id,source_kind,source_id,source_version);
CREATE TRIGGER pharmacy_hearing_facts_append_only_update BEFORE UPDATE ON pharmacy_hearing_facts
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER pharmacy_hearing_facts_append_only_delete BEFORE DELETE ON pharmacy_hearing_facts
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER pharmacy_life_rules_links BEFORE INSERT ON pharmacy_life_rules
WHEN (NEW.supersedes IS NOT NULL AND NOT EXISTS(
    SELECT 1 FROM pharmacy_life_rules WHERE rule_id=NEW.supersedes AND patient_id=NEW.patient_id AND version=NEW.version-1))
  OR (NEW.fact_id IS NOT NULL AND NOT EXISTS(
    SELECT 1 FROM pharmacy_hearing_facts WHERE patient_id=NEW.patient_id AND fact_id=NEW.fact_id AND version=NEW.fact_version))
BEGIN SELECT RAISE(ABORT, 'patient_mismatch'); END;
CREATE TRIGGER pharmacy_life_exceptions_links BEFORE INSERT ON pharmacy_life_exceptions
WHEN NOT EXISTS(SELECT 1 FROM pharmacy_life_rules WHERE rule_id=NEW.rule_id AND patient_id=NEW.patient_id AND version=NEW.rule_version)
  OR (NEW.supersedes IS NOT NULL AND NOT EXISTS(
    SELECT 1 FROM pharmacy_life_exceptions WHERE exception_id=NEW.supersedes AND patient_id=NEW.patient_id
    AND rule_id=NEW.rule_id AND day=NEW.day AND version=NEW.version-1))
  OR (NEW.fact_id IS NOT NULL AND NOT EXISTS(
    SELECT 1 FROM pharmacy_hearing_facts WHERE patient_id=NEW.patient_id AND fact_id=NEW.fact_id AND version=NEW.fact_version))
BEGIN SELECT RAISE(ABORT, 'patient_mismatch'); END;

-- 会話下書き・手動引用・聞き取り経由・編集後・再利用後の由来を保存先の版と範囲へ結ぶ不変台帳。
-- 推論依頼番号のない手動引用や再利用でも、会話由来と由来不明をクラウド・共有・診断から確実に除外する。
CREATE TABLE pharmacy_transcript_provenance (
  provenance_id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  visit_id INTEGER NOT NULL REFERENCES visits(visit_id),
  target_kind TEXT NOT NULL CHECK (target_kind IN ('record','hearing','plan','profile','carryover','report','other')),
  target_id INTEGER NOT NULL CHECK (target_id > 0),
  target_version INTEGER NOT NULL CHECK (target_version > 0),
  field TEXT NOT NULL CHECK (field <> ''),
  origin_kind TEXT NOT NULL CHECK (origin_kind IN ('conversation_draft','transcript_direct','transcript_hearing','manual_edit_of_transcript','reused_transcript','unknown')),
  audio_id INTEGER,
  transcript_version INTEGER,
  segment_n INTEGER,
  correction_version INTEGER,
  hearing_fact_id INTEGER REFERENCES pharmacy_hearing_facts(fact_id),
  inference_request_id INTEGER,
  span_start INTEGER CHECK (span_start IS NULL OR span_start >= 0),
  span_end INTEGER CHECK (span_end IS NULL OR span_end > span_start),
  excerpt_digest TEXT NOT NULL CHECK (length(excerpt_digest) = 64),
  actor INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL,
  CHECK ((span_start IS NULL) = (span_end IS NULL))
);
CREATE INDEX pharmacy_transcript_provenance_target ON pharmacy_transcript_provenance(target_kind, target_id, target_version, field);
CREATE INDEX pharmacy_transcript_provenance_patient ON pharmacy_transcript_provenance(patient_id, visit_id, provenance_id);
CREATE TRIGGER pharmacy_transcript_provenance_append_only_update BEFORE UPDATE ON pharmacy_transcript_provenance
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER pharmacy_transcript_provenance_append_only_delete BEFORE DELETE ON pharmacy_transcript_provenance
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
