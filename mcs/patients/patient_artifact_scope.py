"""Bound the artifacts patient readers may use, via indexed patient and post lookups."""
import inference_baseline

# ``message_id IN (SELECT message_id FROM messages WHERE ...)`` has no index that leads with
# message_id for every row (idx_artifacts_extract_probe is partial), so SQLite answers it, alone
# or OR-ed with project_id=?, with a scan of the whole artifacts table: 13-18 s per query on a
# ledger of about 820,000 artifacts, repeated for every size and NUL check of a patient read.
# Here the posts drive the lookup and every kind is named, so each post is an equality search
# on idx_artifacts_kind_msg(kind, message_id) with or without sqlite_stat1, the same shape as
# rollup_source_signature; the kinds CTE only walks the distinct keys of that covering index.
# Keep NULL and unrecognized kinds under all limits. The only exclusions are the
# comparison copies, which neither the event nor measurement reader materializes.
_BASELINES = ",".join(f"'{kind}'" for kind in inference_baseline.KINDS)
_READ_SCOPE = f"(kind IS NULL OR kind NOT IN ({_BASELINES}))"
_KINDS = "WITH kinds(kind) AS (SELECT DISTINCT kind FROM artifacts) "
_POSTS = ("SELECT a._rowid_ FROM kinds AS k CROSS JOIN messages AS m "
          "CROSS JOIN artifacts AS a ON a.kind IS k.kind AND a.message_id=m.message_id WHERE ")

# The patient's own artifacts plus those of its posts, bound as (project_id, project_id).
PATIENT_ARTIFACTS = (f"{_READ_SCOPE} AND _rowid_ IN ({_KINDS}SELECT _rowid_ FROM artifacts WHERE project_id=? "
                     f"UNION {_POSTS}m.project_id=?)")

# The artifacts of one post of the patient, bound as (project_id, message_id).
POST_ARTIFACTS = f"{_READ_SCOPE} AND _rowid_ IN ({_KINDS}{_POSTS}m.project_id=? AND m.message_id=?)"
