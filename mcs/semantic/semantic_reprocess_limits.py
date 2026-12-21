"""Scan-control values and SQL fragments of the inference reprocess pass.

These bound how much the pass reads, adopts and waits for (time shares, row
and backlog limits, scheduler keys, column lists). They never change what an
analysis means, so they live outside semantic_reprocess: that module's
upper-case constants are part of the candidate fingerprint
(semantic_candidate._constants_witness), and moving one of these values must
not ask an approved canonical setup to approve its candidates again. Import
the module (``import semantic_reprocess_limits as _limits``), never the names,
so none of them lands back in a fingerprinted module."""


# Retired jobs (failed with reason_code semantic_retired) never enter either
# priority candidate query: they would hold a slot on every pass.
NOT_RETIRED_SQL = "AND NOT (j.state='failed' AND j.reason_code IS 'semantic_retired') "

# The job count and both patient checks must exclude the same revoked rooms.
DENIED_REASONS = ('forbidden', 'permission_denied', 'access_revoked')

# Rows one patient may take of a priority read (at most 16 when a pass reads
# 32): one active patient's backlog can no longer fill the whole slice, and
# patients past their daily cap are not read at all.
PRIORITY_ROWS_PER_PATIENT = 4

# The columns a planned row needs, read for one post at a time.
PLAN_ROW_COLUMNS = ('m.message_id,m.project_id,m.parent_id,m.body_state,m.body_text,m.posted_at_ts,'
                     'p.project_id AS patient_id,p.fetch_reason,'
                     'COALESCE(p.is_archived,0) AS patient_archived')

PLAN_ROW_SQL = ('SELECT ' + PLAN_ROW_COLUMNS + ' FROM messages m '
                 'LEFT JOIN patients p ON p.project_id=m.project_id ')

# Share of a pass's remaining time kept for the bulk keyset walk. The priority
# slices (stub and active-patient scans plus their planning) stop at the rest,
# so a slow priority query can no longer leave the cursor where it was; the
# walk is the completeness backstop and the only path for archived patients.
REPROCESS_BULK_RESERVE = 0.3

# Evaluation window for the one row a live pass always plans when its own
# deadline has already run out, so a loop-only check is not cut short.
REPROCESS_FLOOR_ROW_S = 1.0

# Due reprocess-only jobs waiting in the drain at or above which the bulk walk
# adopts nothing more (the priority slice of active patients' recent posts and
# stubs still does, within the daily and per-patient caps). On the production ledger (counted 2026-12-21) the drain finished
# 4,002 of them in the last 7 days, about 570 a day, so the queue never holds
# more than about one day of that work; the daily and per-patient caps alone
# kept adding to it whatever the drain managed.
REPROCESS_BACKLOG_MAX = 500

# Replay reasons meaning only the generation moved, never the input or the
# targets: a finished job adopted for these alone redoes only the summaries
# semantic_reprocess._summary_redo_targets lists (payload summary_redo_targets).
GENERATION_ONLY_REASONS = frozenset({'stale_execution_generation', 'legacy_summary_generation'})

# Scheduler key counting consecutive live passes that moved nothing although
# work could remain; health reads it as semantic_jobs.reprocess_idle.
IDLE_KEY = 'inference_reprocess_idle'

# Statuses whose zero progress is expected: disabled, finished or waiting for
# new input, or held back by the daily adoption cap.
IDLE_EXPECTED = frozenset({'off', 'waiting', 'complete', 'cap_waiting'})
