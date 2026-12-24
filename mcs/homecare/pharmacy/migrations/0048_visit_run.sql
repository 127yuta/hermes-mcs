CREATE TABLE pharmacy_visit_run_details (
  episode_id INTEGER PRIMARY KEY REFERENCES pharmacy_visit_episodes(episode_id),
  external_id INTEGER REFERENCES external_visits(external_id),
  organization_id INTEGER REFERENCES organizations(organization_id),
  organization TEXT NOT NULL,
  doctor TEXT NOT NULL,
  house_call_time TEXT NOT NULL,
  joined_time TEXT NOT NULL,
  left_time TEXT NOT NULL,
  absence TEXT NOT NULL CHECK(absence IN ('','no_house_call','schedule','other')),
  absence_note TEXT NOT NULL,
  no_receipt INTEGER NOT NULL CHECK(no_receipt IN (0,1))
);
