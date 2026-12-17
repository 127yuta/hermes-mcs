"""Select one patient's artifact rows through indexed lookups instead of a full table scan."""

# The patient's own artifacts plus those of its posts, bound as (project_id, project_id).
#
# ``project_id=? OR message_id IN (SELECT ... WHERE project_id=?)`` has no index that leads with
# message_id for every row (idx_artifacts_extract_probe is partial), so SQLite answers it with a
# scan of the whole artifacts table: 13-18 s per query on a ledger of about 820,000 artifacts,
# repeated for every size and NUL check each time the care board opens a patient.
# Here the posts drive the lookup and every kind is named, so each post is an equality search
# on idx_artifacts_kind_msg(kind, message_id) with or without sqlite_stat1, the same shape as
# rollup_source_signature. The selected rows are exactly those of the OR form.
PATIENT_ARTIFACTS = (
    "_rowid_ IN (WITH kinds(kind) AS (SELECT DISTINCT kind FROM artifacts) "
    "SELECT _rowid_ FROM artifacts WHERE project_id=? "
    "UNION SELECT a._rowid_ FROM kinds AS k CROSS JOIN messages AS m "
    "CROSS JOIN artifacts AS a ON a.kind IS k.kind AND a.message_id=m.message_id "
    "WHERE m.project_id=?)")
