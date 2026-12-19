-- One chart may arrive as one or both rooms. The first automatic registration
-- supplies an initial link. Staff link/unlink decisions always supersede it.
CREATE TABLE mcs_patient_channels (
    project_id INTEGER PRIMARY KEY CHECK (project_id > 0),
    karte_id INTEGER NOT NULL CHECK (karte_id > 0),
    project_type TEXT NOT NULL CHECK (project_type IN ('medical','patient')),
    registered_patient_id INTEGER UNIQUE REFERENCES patients(patient_id),
    created_at REAL NOT NULL,
    UNIQUE (karte_id,project_type)
);
CREATE UNIQUE INDEX mcs_one_registration_per_chart
    ON mcs_patient_channels(karte_id) WHERE registered_patient_id IS NOT NULL;

-- Negative IDs distinguish an automatic link from the subsequent, positive
-- staff event IDs. Existing IDs, actor requirements and append-only triggers stay intact.
CREATE VIEW patient_mcs_actions AS
    SELECT link_id,patient_id,project_id,action,kind,reason,actor_staff_id,at FROM patient_mcs_links
    UNION ALL
    SELECT -registered_patient_id,registered_patient_id,project_id,'link','patient_room',
           'MCSから自動登録',NULL,created_at FROM mcs_patient_channels WHERE registered_patient_id IS NOT NULL;
