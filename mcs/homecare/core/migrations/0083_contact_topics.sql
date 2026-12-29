-- 同じ患者への1回の連絡で扱った用件。通話の先頭の記録を共通番号にする。
-- 施設巡回の call_id は共有しない。取消しの正本は個々の contact_logs.reverses_id。
CREATE TABLE contact_topic_links (
  contact_id INTEGER PRIMARY KEY REFERENCES contact_logs(contact_id),
  group_id INTEGER NOT NULL REFERENCES contact_logs(contact_id),
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  actor INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL,
  recipient_version TEXT NOT NULL CHECK(length(recipient_version)=64),
  inquiry_version INTEGER CHECK(inquiry_version>0),
  carryover_id INTEGER REFERENCES visit_carryovers(carryover_id),
  source_version TEXT NOT NULL DEFAULT '',
  answer_kind TEXT NOT NULL CHECK(answer_kind IN ('direct','hearsay','partial','none')),
  CHECK(group_id<=contact_id),
  CHECK((carryover_id IS NULL)=(source_version='')),
  UNIQUE(group_id,carryover_id)
);
CREATE INDEX contact_topic_links_patient ON contact_topic_links(patient_id,carryover_id,contact_id);
CREATE TRIGGER contact_topic_links_owner BEFORE INSERT ON contact_topic_links
WHEN NOT EXISTS (
  SELECT 1 FROM contact_logs c JOIN contact_logs g ON g.contact_id=NEW.group_id
  WHERE c.contact_id=NEW.contact_id AND c.patient_id=NEW.patient_id AND c.actor=NEW.actor
    AND c.created_at=NEW.created_at AND c.patient_id=g.patient_id AND c.actor=g.actor
    AND c.recipient_kind=g.recipient_kind AND c.recipient_id=g.recipient_id
    AND c.channel=g.channel AND c.direction=g.direction AND c.contacted_at=g.contacted_at
    AND (NEW.carryover_id IS NULL OR EXISTS (SELECT 1 FROM visit_carryovers x
      WHERE x.carryover_id=NEW.carryover_id AND x.patient_id=NEW.patient_id))
)
BEGIN SELECT RAISE(ABORT,'contact_topic_owner'); END;
CREATE TRIGGER contact_topic_links_append_only_update BEFORE UPDATE ON contact_topic_links
BEGIN SELECT RAISE(ABORT,'append_only'); END;
CREATE TRIGGER contact_topic_links_append_only_delete BEFORE DELETE ON contact_topic_links
BEGIN SELECT RAISE(ABORT,'append_only'); END;
