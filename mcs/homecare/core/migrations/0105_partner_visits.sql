-- 依頼元への挨拶・説明の記録（#723）。追記だけ。誤りは打ち消しの行で直し、消さない。
-- 自由文は短く限る。患者の名前・病状は書かない（患者に関わる連絡は連絡の記録の側）。
CREATE TABLE partner_visits (
  partner_visit_id INTEGER PRIMARY KEY,
  organization_id INTEGER NOT NULL REFERENCES organizations(organization_id),
  contact_id INTEGER REFERENCES organization_contacts(contact_id),
  on_date TEXT NOT NULL CHECK (date(on_date) IS on_date),
  kind TEXT NOT NULL CHECK (kind IN ('greeting', 'explanation', 'study', 'materials', 'phone')),
  note TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 200),
  staff_id INTEGER NOT NULL REFERENCES staff(staff_id),
  at REAL NOT NULL,
  reverses INTEGER REFERENCES partner_visits(partner_visit_id)
);
CREATE INDEX partner_visits_org ON partner_visits(organization_id, on_date);
CREATE TRIGGER partner_visits_no_update BEFORE UPDATE ON partner_visits
BEGIN SELECT RAISE(ABORT, 'partner_visits is append-only'); END;
CREATE TRIGGER partner_visits_no_delete BEFORE DELETE ON partner_visits
BEGIN SELECT RAISE(ABORT, 'partner_visits is append-only'); END;
