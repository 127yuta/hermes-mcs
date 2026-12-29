"""Share the persisted semantic projection version between readers and writers."""

# Bump whenever project_v2_doc_legacy's output changes for the same
# canonical document: writers store it in the row meta and reuse an
# existing projection only when the version matches, so a reprocessed
# message never keeps serving an older projection's clinical semantics.
PROJECTION_VERSION = 7
