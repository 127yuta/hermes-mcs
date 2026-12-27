-- A patient can link the same room again. Pin each registration to the decision,
-- including the negative IDs used by automatic imports. Preserve unbound history as 0.
ALTER TABLE patient_professionals ADD COLUMN patient_link_id INTEGER NOT NULL DEFAULT 0;
UPDATE patient_professionals SET patient_link_id=COALESCE((
    SELECT CASE WHEN a.action='link' AND a.kind='patient_room' THEN a.link_id END
    FROM patient_mcs_actions a WHERE a.patient_id=patient_professionals.patient_id
      AND a.at<=patient_professionals.linked_at ORDER BY a.link_id DESC LIMIT 1
),0);
DROP INDEX patient_professional_active;
CREATE UNIQUE INDEX patient_professional_active
    ON patient_professionals(patient_id,patient_link_id,sender_id,sender_type,organization)
    WHERE ended_at IS NULL;

-- A staff-confirmed secondary source retains only its own room's identity snapshot.
CREATE TABLE patient_professional_sources (
    source_id INTEGER PRIMARY KEY,
    professional_id INTEGER NOT NULL REFERENCES patient_professionals(professional_id),
    project_id INTEGER NOT NULL CHECK (project_id > 0),
    name TEXT NOT NULL CHECK (length(trim(name)) > 0),
    profession TEXT NOT NULL,
    organization TEXT NOT NULL,
    message_id INTEGER NOT NULL CHECK (message_id > 0),
    observed_at REAL NOT NULL,
    linked_at REAL NOT NULL,
    linked_by INTEGER NOT NULL REFERENCES staff(staff_id),
    ended_at REAL,
    ended_by INTEGER REFERENCES staff(staff_id),
    CHECK ((ended_at IS NULL) = (ended_by IS NULL))
);
CREATE UNIQUE INDEX patient_professional_sources_active
    ON patient_professional_sources(professional_id,project_id) WHERE ended_at IS NULL;

-- An explicit decision attaches to one registration, source room and observed episode.
-- Names and numbers stay in their respective ledgers. A new decision supersedes an old one.
CREATE TABLE patient_team_reviews (
    review_id INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
    professional_id INTEGER NOT NULL REFERENCES patient_professionals(professional_id),
    project_id INTEGER NOT NULL CHECK (project_id > 0),
    change_key TEXT NOT NULL CHECK (length(change_key) = 64),
    revision TEXT NOT NULL CHECK (length(revision) = 64),
    action TEXT NOT NULL CHECK (action IN ('keep','spelling','update','add','end','hold','later',
                                          'bind','verify_phone','unbind','link_source','unlink_source')),
    actor_staff_id INTEGER NOT NULL REFERENCES staff(staff_id),
    created_at REAL NOT NULL,
    until_day TEXT,
    result_professional_id INTEGER REFERENCES patient_professionals(professional_id),
    link_id INTEGER REFERENCES patient_organizations(link_id),
    contact_id INTEGER REFERENCES organization_contacts(contact_id),
    person_digest TEXT CHECK (length(person_digest) = 64),
    phone_digest TEXT CHECK (length(phone_digest) = 64),
    CHECK ((until_day IS NOT NULL) = (action IN ('hold','later'))),
    CHECK ((result_professional_id IS NOT NULL) = (action IN ('update','add'))),
    CHECK (link_id IS NOT NULL OR contact_id IS NULL),
    CHECK (link_id IS NULL OR action IN ('bind','verify_phone','update')),
    CHECK ((person_digest IS NOT NULL) = (action IN ('bind','verify_phone'))),
    CHECK (person_digest IS NULL OR link_id IS NOT NULL),
    CHECK ((phone_digest IS NOT NULL) = (action = 'verify_phone'))
);
CREATE INDEX patient_team_reviews_person ON patient_team_reviews(professional_id,project_id,review_id);
CREATE INDEX patient_team_reviews_shared ON patient_team_reviews(professional_id,project_id,change_key,review_id)
    WHERE action IN ('keep','spelling','hold','add');
CREATE INDEX patient_team_reviews_personal ON patient_team_reviews(professional_id,project_id,change_key,actor_staff_id,review_id)
    WHERE action='later';
CREATE INDEX patient_team_reviews_contact ON patient_team_reviews(professional_id,project_id,review_id)
    WHERE action IN ('bind','unbind','verify_phone');
CREATE INDEX patient_team_reviews_number ON patient_team_reviews(patient_id,link_id,contact_id,project_id,review_id)
    WHERE link_id IS NOT NULL;
CREATE INDEX patient_team_reviews_result ON patient_team_reviews(result_professional_id,review_id)
    WHERE result_professional_id IS NOT NULL;
CREATE TRIGGER patient_team_reviews_append_only_update BEFORE UPDATE ON patient_team_reviews
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER patient_team_reviews_append_only_delete BEFORE DELETE ON patient_team_reviews
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
