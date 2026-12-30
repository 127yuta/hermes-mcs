"""Read the stamp instance shared by snapshot maintenance and stamp operations."""
from mcs_values import strict_json

# The instance content binds the operation witnesses. Only its metadata signals a snapshot refresh.
INSTANCE_KIND = "mcs_stamp_instance_v1"
LOCAL_CONFIRMATION = "local_confirmation"


def instance_metadata(execute):
    """Read only the stamp instance's optional metadata; use the caller's deadline-aware SQL path."""
    columns = {row[1] for row in execute("PRAGMA table_info(artifacts)")}
    if not {"artifact_id", "kind", "project_id", "message_id", "meta"} <= columns:
        return None
    # One indexed lookup, including on a ledger with a long operation history.
    row = execute("SELECT artifact_id,CAST(meta AS BLOB) FROM artifacts WHERE kind=? "
                  "AND project_id IS NULL AND message_id IS NULL ORDER BY artifact_id DESC LIMIT 1",
                  (INSTANCE_KIND,)).fetchone()
    if not row:
        return None
    try:
        meta = strict_json(row[1])
    except (TypeError, ValueError, RecursionError):
        return None
    return (row[0], meta) if isinstance(meta, dict) else None
