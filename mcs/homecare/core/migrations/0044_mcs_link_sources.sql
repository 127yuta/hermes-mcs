-- The original project is on the append-only staff decision. Record only
-- additional rooms that were shown in the same confirmation, never a room
-- that appeared later. Automatic links have no staff decision here.
CREATE TABLE patient_mcs_link_sources (
    link_id INTEGER NOT NULL REFERENCES patient_mcs_links(link_id),
    project_id INTEGER NOT NULL REFERENCES mcs_patient_channels(project_id),
    PRIMARY KEY (link_id,project_id)
) WITHOUT ROWID;

CREATE TRIGGER patient_mcs_link_sources_no_update BEFORE UPDATE ON patient_mcs_link_sources
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER patient_mcs_link_sources_no_delete BEFORE DELETE ON patient_mcs_link_sources
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
