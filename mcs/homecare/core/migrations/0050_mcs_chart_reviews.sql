-- Observations only. A disputed room is neither a channel nor a staff decision.
CREATE TABLE mcs_chart_reviews (
    karte_id INTEGER NOT NULL,
    project_id INTEGER NOT NULL,
    PRIMARY KEY (karte_id, project_id)
) WITHOUT ROWID;
