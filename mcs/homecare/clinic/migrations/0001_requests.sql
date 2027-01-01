-- The clinic's house-call requests (#2009). One row per request taken by the reception:
-- who asked, when it happened and was received, why, who owns the next step, and the version.
-- patient_id stays NULL while the patient is unmatched: the ledger never auto-links a request
-- from an ambiguous name or a facility room. The linked house-call visit is a reference, not a copy.
CREATE TABLE clinic_requests (
  request_id INTEGER PRIMARY KEY,
  patient_id INTEGER REFERENCES patients(patient_id),
  patient_hint TEXT NOT NULL DEFAULT '' CHECK (length(patient_hint) <= 100),
  state TEXT NOT NULL CHECK (state IN ('matching','triage','callback','phone_done','dispatch','withdrawn')),
  source TEXT NOT NULL CHECK (source IN ('phone','mcs','other')),
  source_ref TEXT NOT NULL DEFAULT '' CHECK (length(source_ref) <= 200),
  occurred_at TEXT NOT NULL CHECK (occurred_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-2][0-9]:[0-5][0-9]'),
  received_at TEXT NOT NULL CHECK (received_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-2][0-9]:[0-5][0-9]'),
  requester TEXT NOT NULL CHECK (length(trim(requester)) BETWEEN 1 AND 100),
  reason TEXT NOT NULL CHECK (length(trim(reason)) BETWEEN 1 AND 500),
  assignee_id INTEGER REFERENCES staff(staff_id),
  next_action TEXT NOT NULL DEFAULT '' CHECK (length(next_action) <= 200),
  deadline TEXT NOT NULL DEFAULT '' CHECK (deadline = '' OR deadline GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-2][0-9]:[0-5][0-9]'),
  contact_id INTEGER REFERENCES contact_logs(contact_id),
  visit_id INTEGER REFERENCES visits(visit_id),
  version INTEGER NOT NULL DEFAULT 1,
  created_by INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX clinic_requests_patient ON clinic_requests(patient_id, state);
CREATE INDEX clinic_requests_state ON clinic_requests(state, received_at);
