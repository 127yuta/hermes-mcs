"""Maintain source generations, invalidation and durable semantic intake on a borrowed ledger transaction."""
import hashlib
import json
import sqlite3
import time
import uuid
from dataclasses import dataclass

from mcs_util import loads_dict

UNSENT_DEFERS_KEY = "unsent_defers"
DISPATCH_RECHECK_KEY = "dispatch_recheck"


def reset_unsent_defers(payload):
    """Clear defer accounting when a new job input replaces the old one."""
    payload.pop(UNSENT_DEFERS_KEY, None)
    payload.pop(DISPATCH_RECHECK_KEY, None)


def _bump_inference_epoch_tx(db, field):
    if field not in ('source_epoch', 'analysis_epoch', 'job_state_epoch'):
        raise ValueError('inference_epoch_field_invalid')
    if not db.in_transaction:
        raise ValueError(f'inference_{field}_transaction_required')
    row = db.execute("SELECT payload FROM fetch_jobs WHERE kind='semantic_sched' "
                     'AND project_id=0 AND message_id=0').fetchone()
    if row is None:
        return
    state = loads_dict(row[0]) or {}
    if field == 'job_state_epoch':
        from inference_version import is_current
        progress = state.get('inference_reprocess')
        if (not is_current(progress) or progress.get('phase') not in
                ('seed', 'verify', 'verify_patients', 'waiting', 'complete')):
            return
    value = state.get(field, 0)
    if type(value) is not int or not 0 <= value < 2**63 - 1:
        db.execute(f"UPDATE fetch_jobs SET payload=json_set(payload,'$.{field}_invalid',json('true')) "
                   "WHERE kind='semantic_sched' AND project_id=0 AND message_id=0 AND json_valid(payload)")
        return
    db.execute(f"UPDATE fetch_jobs SET payload=json_set(payload,'$.{field}',?) "
               "WHERE kind='semantic_sched' AND project_id=0 AND message_id=0 AND json_valid(payload)", (value + 1,))


def bump_inference_analysis_epoch_tx(db, project_id=None):
    """Update the adopted-input witness on a borrowed active transaction, without committing or closing it."""
    from inference_version import current_meta_pred
    _bump_inference_epoch_tx(db, 'analysis_epoch')
    if project_id is not None:
        db.execute("DELETE FROM artifacts WHERE kind='patient_rollup' AND project_id=? AND "
                   + current_meta_pred('meta'), (project_id,))


def bump_semantic_job_state_epoch_tx(db):
    """Bookmark real job state transitions for an existing replay, without changing its input budget."""
    _bump_inference_epoch_tx(db, 'job_state_epoch')


@dataclass(frozen=True)
class _SeedIntent:
    """Arrival and replay policy shared by every thread in one intake."""

    project_id: int
    origin: dict
    reasons: list[str] | None
    now: float
    eligible: bool
    notification_free: bool
    execution: str | None
    # Posts whose summary a generation-only replay redoes (None: every target)
    summary_redo: tuple | None = None

    @classmethod
    def from_origin(cls, project_id, origin, reasons, summary_redo=None):
        fields = origin if isinstance(origin, dict) else {}
        execution = (fields.get("inference_generation")
                     if fields.get("source") == "inference_reprocess" else None)
        return cls(project_id, origin, reasons, time.time(),
                   eligible=fields.get("event_id") is not None,
                   notification_free=fields.get("notification_free") is True,
                   execution=execution,
                   summary_redo=(tuple(sorted(set(summary_redo)))
                                 if execution is not None and summary_redo is not None else None))

    def apply_replay(self, payload, *, previous=None, preserve_live=False, restrict=False):
        """Keep reasons across slices of one input, never across a reset.

        ``restrict``: the caller verified this replay re-binds a finished job
        for another generation only (or extends or re-binds one that already
        does); the summaries it redoes are listed in summary_redo_targets, and the
        executor reuses the other targets' audited earlier-generation pairs.
        Without it the field is dropped, so every target is redone."""
        payload.pop("summary_redo_targets", None)
        if self.execution is None:
            if previous is None:
                payload.pop("reprocess_reasons", None)
            return
        payload["execution_generation"] = self.execution
        payload["execution_contract"] = 1
        if self.reasons is not None:
            prior = previous.get("reprocess_reasons") if previous is not None else None
            reasons = [r for r in prior if type(r) is str] if isinstance(prior, list) else []
            payload["reprocess_reasons"] = list(dict.fromkeys([*reasons, *self.reasons]))
        if restrict:
            # A later slice that names no posts of its own (a sibling of a
            # thread already listed) keeps the narrowed list it extends.
            prior = previous.get("summary_redo_targets") if previous is not None else None
            prior = prior if isinstance(prior, list) else None
            if self.summary_redo is not None or prior is not None:
                payload["summary_redo_targets"] = sorted({*(prior or ()), *(self.summary_redo or ())})
        if not preserve_live:
            payload["reprocess_only"] = True


@dataclass(frozen=True)
class _SeedChange:
    """Which input or target changes warrant a new retry budget."""

    source_changed: bool
    input_changed: bool
    target_growth: bool
    reset_auto_retry: bool

    @classmethod
    def compare(cls, old, state, source_generation, execution, *, added_targets):
        from inference_version import is_current
        # A pending replay enumerates a thread across multiple slices. New
        # targets of the same input keep its current attempts and backoff.
        same_source = old.get("source_generation") == source_generation
        growth = execution is not None and same_source and state == "pending" and added_targets
        source_changed = not same_source or (added_targets and not growth)
        # Bind an old terminal assessment to a replay generation only once.
        unbound_done = (state == "done" and "execution_contract" not in old
                        and "execution_generation" not in old)
        rebound = (execution is not None and (unbound_done or (
            old.get("execution_contract") == 1 and old.get("execution_generation") != execution)))
        reset_auto = source_changed or not is_current(old)
        return cls(source_changed=source_changed, input_changed=reset_auto or rebound,
                   target_growth=growth, reset_auto_retry=reset_auto)


class LedgerSemanticSourcesMixin:
    """Maintain derivation input witnesses and jobs using the caller's existing connection."""

    def _message_thread_roots(self, project_id: int, message_id: int,
                              *roots: int | None) -> set[int]:
        """Include the message itself when stored direct replies still treat it as root."""
        affected = {root for root in roots if root is not None}
        if message_id not in affected and self.db.execute(
                "SELECT 1 FROM messages WHERE project_id=? AND parent_id=? LIMIT 1",
                (project_id, message_id)).fetchone() is not None:
            affected.add(message_id)
        return affected

    def _semantic_generation_snapshot(self, messages, *, semantic=True) -> dict:
        """Capture each original and its affected threads before saving a batch."""
        if not isinstance(messages, (list, tuple)):
            messages = list(messages)
        if not messages:
            return {}
        # Reserve before checking tracking state or reading membership. A
        # deferred transaction alone cannot exclude a concurrent projection.
        self._reserve_message_writer()
        if not (semantic or self._needs_semantic_source_tracking()):
            return {}

        observed = {}
        for message in messages:
            for row in [message, *(getattr(message, "replies", None) or [])]:
                project_id = getattr(row, "project_id", None)
                message_id = getattr(row, "message_id", None)
                if project_id is not None and message_id is not None:
                    parents = observed.setdefault(project_id, {}).setdefault(message_id, set())
                    parents.add(getattr(row, "parent_id", None))

        snapshot = {}
        for project_id, parents_by_id in observed.items():
            members = self._semantic_members(project_id, parents_by_id)
            has_children = {r[0] for r in self.db.execute(
                "SELECT DISTINCT parent_id FROM json_each(?) ids CROSS JOIN messages "
                "ON parent_id=ids.value WHERE project_id=?", (json.dumps(list(parents_by_id)), project_id))}
            roots_by_id = {}
            for mid, parents in parents_by_id.items():
                member = members.get(mid)
                roots = parents - {None}
                # An omitted parent retains the stored root. An entirely new
                # reply has no previous root, but may already have children.
                if member is not None or None in parents:
                    parent = member["parent_id"] if member is not None else None
                    roots.add(parent if parent is not None else mid)
                if mid in has_children:
                    roots.add(mid)
                roots_by_id[mid] = roots

            generations = self._semantic_source_generations(
                project_id, {root for roots in roots_by_id.values() for root in roots})
            for mid, roots in roots_by_id.items():
                snapshot[(project_id, mid)] = (
                    {root: generations[root] for root in roots},
                    self._semantic_digest(members[mid]) if mid in members else None)
        return snapshot

    def _needs_semantic_source_tracking(self) -> bool:
        return self.db.execute(
            "SELECT 1 FROM artifacts WHERE kind IN "
            "('canonical_projection','semantic_facts_v4','extract_v1','extract_llm',"
            "'patient_context_scan_chunk_v1','inference_dependency_loss') LIMIT 1"
        ).fetchone() is not None or self.db.execute(
            "SELECT 1 FROM fetch_jobs WHERE kind='semantic_sched' AND project_id=0 "
            "AND message_id=0 AND CASE WHEN json_valid(payload) THEN "
            "json_type(payload,'$.inference_reprocess')='object' END LIMIT 1"
        ).fetchone() is not None

    def bump_inference_source_epoch_tx(self):
        """Record a real original/scope input change in the caller's active transaction."""
        _bump_inference_epoch_tx(self.db, 'source_epoch')

    def bump_inference_analysis_epoch_tx(self, project_id=None):
        """Record an adopted extraction change and expire only the current rollup in the same transaction."""
        bump_inference_analysis_epoch_tx(self.db, project_id)

    def _invalidate_thread_projections(self, project_id: int, root: int,
                                       *, invalidated_roots: set | None = None, source_changed=True,
                                       keep=()):
        """Invalidate the thread's published projections; ``keep`` names posts left valid
        (a generation-only replay's kept posts, _kept_projection_posts)."""
        from inference_version import current_meta_pred
        key = (project_id, root)
        source_key = ('source', project_id, root)
        source_dirty = source_changed and (invalidated_roots is None or source_key not in invalidated_roots)
        changed = 0
        if invalidated_roots is None or key not in invalidated_roots:
            changed = self.db.execute("""
              UPDATE artifacts SET meta=json_set(meta,'$.invalidated',json('true'))
              WHERE kind IN ('canonical_projection','semantic_facts_v4')
                AND project_id=?
                AND json_valid(meta)
                AND json_extract(meta,'$.invalidated') IS NOT 1
                AND message_id IN (SELECT message_id FROM messages
                  WHERE project_id=? AND (message_id=? OR parent_id=?))
                AND message_id NOT IN (SELECT value FROM json_each(?))
            """, (project_id, project_id, root, root, json.dumps(sorted(keep)))).rowcount
        if source_dirty:
            self.bump_inference_source_epoch_tx()
            if invalidated_roots is not None:
                invalidated_roots.add(source_key)
        if changed or source_dirty:
            self.db.execute(
                "DELETE FROM artifacts WHERE kind='patient_rollup' AND project_id=? AND "
                + current_meta_pred('meta'),
                (project_id,))
        if invalidated_roots is not None:
            invalidated_roots.add(key)

    def _semantic_changed_ids(self, before: dict, *,
                              invalidated_roots: set | None = None) -> dict[int, list[int]]:
        """Invalidate changed threads and return only touched, changed members."""
        invalidated_roots = set() if invalidated_roots is None else invalidated_roots
        by_project = {}
        for (project_id, mid), snapshot in before.items():
            by_project.setdefault(project_id, {})[mid] = snapshot

        changed = {}
        for project_id, snapshots in by_project.items():
            members = self._semantic_members(project_id, snapshots)
            touched = {}
            for mid, (roots, previous) in snapshots.items():
                current = self._semantic_digest(members[mid]) if mid in members else None
                if current != previous:
                    touched[mid] = roots
            if not touched:
                continue
            generations = self._semantic_source_generations(
                project_id, {root for roots in touched.values() for root in roots})
            affected = set()
            for mid, roots in touched.items():
                for root, previous in roots.items():
                    if generations[root] != previous:
                        affected.add(mid)
                        self._invalidate_thread_projections(
                            project_id, root, invalidated_roots=invalidated_roots)
            if affected:
                changed[project_id] = sorted(affected)
        return changed

    def _semantic_members(self, project_id, message_ids, *, include_replies=False):
        """Read current inputs in thread order, including revisions and active files.

        Drive point lookups with the captured IDs, even on databases without
        ANALYZE statistics. A reply can itself be a requested root, so include
        the union of requested IDs and direct children exactly once.
        """
        if not message_ids:
            return {}
        replies = ("UNION SELECT m.message_id FROM requested CROSS JOIN messages m "
                   "ON m.parent_id=requested.mid" if include_replies else "")
        # Only a thread digest depends on chronology. A point lookup by
        # member ID does not need a temporary sort of all captured bodies.
        order = "ORDER BY posted_at_ts,message_id" if include_replies else ""
        rows = self.db.execute(f"""
            WITH requested(mid) AS (SELECT value FROM json_each(?)),
                 members(mid) AS (SELECT mid FROM requested {replies})
            SELECT message_id,parent_id,content_hash,body_state,body_text,
                   reply_count,sender_id,sender_name,sender_type,profession,
                   organization,posted_at,
                   (SELECT COALESCE(MAX(r.seq),1) FROM message_revisions r
                    WHERE r.message_id=messages.message_id) AS source_occurrence
            FROM members CROSS JOIN messages ON message_id=members.mid
            WHERE project_id=? {order}
        """, (json.dumps(list(message_ids)), project_id))
        members = {row["message_id"]: self._semantic_member(row) for row in rows}
        if members:
            for row in self.db.execute(
                    "SELECT message_id,attachment_id,file_id,name,bytes,sha256,state "
                    "FROM attachments WHERE message_id IN (SELECT value FROM json_each(?)) "
                    "AND state != 'withdrawn' ORDER BY attachment_id", (json.dumps(list(members)),)):
                item = dict(row)
                members[item.pop("message_id")]["attachments"].append(item)
        return members

    @staticmethod
    def _semantic_member(row) -> dict:
        """Canonical member shared by per-thread and per-message fingerprints."""
        body_digest = hashlib.sha256((row["body_text"] or "").encode()).hexdigest()
        return {
            "message_id": row["message_id"],
            "parent_id": row["parent_id"],
            "revision": row["content_hash"] or body_digest,
            "body_digest": body_digest,
            "source_occurrence": row["source_occurrence"],
            "body_state": row["body_state"] or "unknown",
            "reply_count": row["reply_count"] or 0,
            "sender_id": row["sender_id"],
            "sender_name": row["sender_name"] or "",
            "sender_type": row["sender_type"] or "",
            "profession": row["profession"] or "",
            "organization": row["organization"] or "",
            "posted_at": row["posted_at"] or "",
            "attachments": [],
        }

    @staticmethod
    def _semantic_digest(payload) -> str:
        return hashlib.sha256(json.dumps(
            payload, ensure_ascii=False, sort_keys=True,
            separators=(",", ":")).encode()).hexdigest()

    def _semantic_source_generation(self, project_id: int, root: int) -> str:
        """Digest the stored thread input used by a semantic seed.

        This is deliberately semantic-specific.  Generic fetch jobs retain
        their existing revive/reset contract; semantic retries need a stable
        input generation so replaying the same input cannot silently erase
        its accumulated attempts.
        """
        return self._semantic_source_generations(project_id, {root})[root]

    def _semantic_source_generations(self, project_id: int, roots) -> dict:
        """Batch equivalent of _semantic_source_generation for many roots.

        A row belongs to a thread root when message_id=root or parent_id=root.
        Look up the union of the requested IDs and their direct replies once.
        A reply may itself be a requested root, so COALESCE cannot replace it.
        """
        roots = set(roots)
        if not roots:
            return {}
        members = self._semantic_members(project_id, roots, include_replies=True)
        threads = {root: [] for root in roots}
        for mid, member in members.items():
            parent_id = member["parent_id"]
            if mid in roots:
                threads[mid].append(member)
            if parent_id in roots and parent_id != mid:
                threads[parent_id].append(member)
        return {root: self._semantic_digest(rows) for root, rows in threads.items()}

    def _semantic_message_fingerprint(self, project_id: int,
                                      message_id: int) -> str | None:
        """Digest one touched row using the thread input fields."""
        members = self._semantic_members(project_id, [message_id])
        return self._semantic_digest(members[message_id]) if message_id in members else None

    def semantic_seed_tx(self, project_id: int, message_ids: list,
                          origin: dict, *, invalidated_roots: set | None = None,
                          _source_generation: str | None = None,
                          _eligible_ids: set | None = None,
                          _reprocess_reasons: list[str] | None = None,
                          _summary_redo_targets: list[int] | None = None):
        """Durably seed semantic work after the caller checks for a result reader.

        Caller holds `with self.db` so job creation commits (or rolls back)
        with its message and notify intent (INV-06, spec §18.1). This low-level
        method has no config and does not decide whether semantic results are
        consumed. Jobs are keyed by thread root so one job covers a post plus
        its replies; a new arrival on an evaluated thread revives the job."""
        import semantic_intake_hold
        # Pause holds execution, not durable intake; callers with no result
        # reader (semantic_policy.primary_verdicts_consumed) do not seed.
        if not message_ids:
            return
        semantic_intake_hold.validate_indexes(self.db)
        if self.db.execute("SELECT 1 FROM temp.sqlite_schema WHERE type IN ('table','view') "
                           "AND lower(name) IN ('fetch_jobs','artifacts','notify_outbox') LIMIT 1").fetchone():
            raise sqlite3.DatabaseError('semantic_seed_temp_shadow')
        q = ("SELECT message_id,COALESCE(parent_id,message_id) r "
             "FROM json_each(?) ids CROSS JOIN messages ON message_id=ids.value "
             "WHERE project_id=? ORDER BY r,posted_at_ts,message_id")
        roots: dict[int, list] = {}
        for r in self.db.execute(q, (json.dumps(list(dict.fromkeys(message_ids))), project_id)):
            roots.setdefault(r["r"], []).append(r["message_id"])
        intent = _SeedIntent.from_origin(project_id, origin, _reprocess_reasons, _summary_redo_targets)
        # Standalone seeds can reach this point before the first write
        # opens a transaction. Never share schema checks across snapshots.
        reader = semantic_intake_hold.SeedReader(self.db) if self.db.in_transaction else None
        for root, ids in roots.items():
            guard = reader or semantic_intake_hold.SeedReader(self.db)
            existing = self.db.execute("""
              SELECT job_id,state,attempts,typeof(payload) AS payload_type FROM fetch_jobs
              WHERE kind='semantic' AND project_id=? AND message_id=?
            """, (project_id, root)).fetchone()
            previous = guard.validated_job(existing, project_id, root) if existing is not None else None
            if ((existing is not None and previous is None) or guard.has_held_root(project_id, root)):
                self._intake_hold_touched = True
                try:
                    semantic_intake_hold.hold_tx(
                        self, project_id, root, ids, origin, eligible_ids=_eligible_ids,
                        source_generation=(_source_generation if _source_generation is not None
                                           else self._semantic_source_generation(project_id, root)))
                except Exception as exc:
                    # Keep the original exception type for callers. The enclosing
                    # message transaction must roll back before recording failure.
                    exc.semantic_intake_hold_write_failed = True
                    raise
                continue
            source_generation = (_source_generation if _source_generation is not None
                                 else self._semantic_source_generation(project_id, root))
            if existing is None:
                self._insert_semantic_job_tx(intent, root, ids, source_generation)
            else:
                self._reseed_semantic_job_tx(intent, root, ids, source_generation, existing["job_id"], previous,
                                             invalidated_roots=invalidated_roots)

    def _preserve_live_arrival(self, intent, state, old, targets):
        """Keep a verified live sibling eligible when a quiet seed joins its thread."""
        import semantic_intake_hold
        import semantic_notice
        if old.get("notification_free"):
            return False
        pending = state == "pending"
        initial_history = (isinstance(intent.origin, dict)
                           and intent.origin.get("source") == "initial_history")
        # Priority alone never grants permission to notify. Check the event
        # stored for this project, or the verified per-target recovery record.
        event = None
        if old.get("eligible"):
            if intent.execution is not None and pending:
                event = intent.origin.get("arrival_event_id")
            elif initial_history and isinstance(old.get("origin"), dict):
                event = old["origin"].get("event_id")
        preserve = type(event) is int and self.db.execute(
            "SELECT 1 FROM notify_outbox WHERE event_id=? AND project_id=? "
            "AND kind='new_messages' AND state!='suppressed'",
            (event, intent.project_id)).fetchone() is not None
        if isinstance(old.get("intake_notification_targets"), dict):
            preserve |= any(semantic_intake_hold.notification_allowed(self, old, intent.project_id, mid)
                            for mid in targets)
        if initial_history and intent.notification_free and pending and old.get("eligible"):
            # A history correction must not silence an unconsumed sibling
            # arrival. The normal per-target gate still excludes the edit.
            preserve |= semantic_notice.origin_event_id(self.db, intent.project_id, sorted(targets)) is not None
        return preserve

    def _merge_seed_origin(self, payload, intent, ids, preserve_live):
        """Retain recorded provenance unless superseded by a real arrival (INV-20)."""
        import semantic_intake_hold
        old_origin = payload.get("origin")
        if intent.eligible or not (isinstance(old_origin, dict) and old_origin.get("event_id") is not None):
            payload["origin"] = intent.origin
        if intent.eligible:
            payload["eligible"] = True
            if isinstance(payload.get("intake_notification_targets"), dict):
                arrival_ids = semantic_intake_hold._arrival_targets(
                    self.db, intent.project_id, intent.origin["event_id"], strict=True)
                payload["intake_notification_targets"].update({
                    str(mid): self._semantic_message_fingerprint(intent.project_id, mid)
                    for mid in ids if mid in arrival_ids})
            # A new arrival supersedes suppression from an earlier replay.
            for name in ("notification_free", "reprocess_only", "reprocess_reasons",
                         "execution_generation", "execution_contract"):
                payload.pop(name, None)
        elif intent.notification_free and not preserve_live:
            payload["notification_free"] = True

    def _insert_semantic_job_tx(self, intent, root, ids, source_generation):
        from inference_version import CURRENT_VERSION, VERSION_KEY
        payload = {"targets": sorted(set(ids)), VERSION_KEY: CURRENT_VERSION,
                   "origin": intent.origin, "generation": uuid.uuid4().hex,
                   "source_generation": source_generation, "input_changed_at": int(intent.now)}
        intent.apply_replay(payload)
        if intent.eligible:
            payload["eligible"] = True
        elif intent.notification_free:
            payload["notification_free"] = True
        self.db.execute("""
          INSERT INTO fetch_jobs(kind,project_id,message_id,parent_id,
            payload,state,next_try,created_at,updated_at)
          VALUES(?,?,?,?,?,'pending',?,?,?)
        """, ("semantic", intent.project_id, root, None,
              json.dumps(payload, ensure_ascii=False, sort_keys=True), intent.now, intent.now, intent.now))

    def _reseed_semantic_job_tx(self, intent, root, ids, source_generation, job_id, old,
                                *, invalidated_roots):
        """Merge into an already validated job without widening its retry budget."""
        from inference_version import CURRENT_VERSION, VERSION_KEY
        # A held job can have unreadable timing data. Consult it only
        # after validation so the new arrival can still be preserved.
        existing = self.db.execute(
            "SELECT job_id,state,attempts,next_try,reason_code FROM fetch_jobs WHERE job_id=?",
            (job_id,)).fetchone()
        if (intent.execution is not None and existing["state"] == "failed"
                and existing["reason_code"] == "semantic_retired"):
            return  # A human-approved retirement is never revived by a replay; arrivals still are.
        stored = old.get("targets")
        targets = {mid for mid in stored if type(mid) is int} if isinstance(stored, list) else set()
        preserve_live = self._preserve_live_arrival(intent, existing["state"], old, targets)
        payload = dict(old)
        payload.pop("priority_review", None)  # A review mark is scoped to the old terminal row.
        payload["targets"] = sorted(targets.union(ids))
        self._merge_seed_origin(payload, intent, ids, preserve_live)

        change = _SeedChange.compare(
            old, existing["state"], source_generation, intent.execution,
            added_targets=len(payload["targets"]) > len(targets))
        if intent.execution is not None and existing["state"] == "done" and not change.input_changed:
            return  # Enumeration alone cannot restart a completed replay.
        payload[VERSION_KEY] = CURRENT_VERSION
        # A redo list narrows a replay only when nothing but the generation
        # moved: a finished job re-bound on the same input, or a later slice
        # or re-bind of a replay that is already narrowed. Any other seed (an arrival, a
        # source or target change, a widened replay) redoes every target.
        prior_redo = old.get("summary_redo_targets")
        narrowed = isinstance(prior_redo, list) and all(type(mid) is int for mid in prior_redo)
        restrict = ((existing["state"] == "done" or narrowed) and not preserve_live and not change.reset_auto_retry
                    and not change.target_growth and len(payload["targets"]) == len(targets)
                    if change.input_changed else narrowed)
        intent.apply_replay(payload, previous=None if change.input_changed else old,
                            preserve_live=preserve_live, restrict=restrict)

        # Fence a worker holding the old target set or origin even when
        # the new job retains its attempts and backoff.
        if (change.input_changed or change.target_growth or existing["state"] != "pending"
                or not isinstance(payload.get("generation"), str)
                or old.get("origin") != payload.get("origin")
                or bool(old.get("eligible")) != bool(payload.get("eligible"))
                or bool(old.get("notification_free")) != bool(payload.get("notification_free"))):
            payload["generation"] = uuid.uuid4().hex
            reset_unsent_defers(payload)
        payload["source_generation"] = source_generation
        if change.source_changed:
            # Retirement (mcs jobs retire) measures age from the last input change.
            payload["input_changed_at"] = int(intent.now)
        if change.input_changed:
            self._invalidate_thread_projections(
                intent.project_id, root, invalidated_roots=invalidated_roots,
                source_changed=change.source_changed and intent.execution is None,
                keep=self._kept_projection_posts(intent.project_id, root, payload.get("summary_redo_targets")))
        self._write_reseed_tx(intent.now, existing, payload, change)

    def _kept_projection_posts(self, project_id, root, redo):
        """Thread posts whose projections a generation-only replay leaves valid.

        Only a narrowed replay (``redo`` is its summary_redo_targets) keeps any:
        the posts it does not redo whose newest summary is of an earlier summary
        meaning generation, the pairs the executor may reuse as is. Their input
        did not move, and the send gate still verifies each projection against
        its audited document and source binding before a pair is reused; any
        other post is invalidated as before."""
        if not isinstance(redo, list):
            return ()
        import semantic_summary_chunks
        kept = []
        for row in self.db.execute(
                "SELECT m.message_id,(SELECT a.meta FROM artifacts a WHERE a.kind='semantic_summary' "
                "AND a.project_id=m.project_id AND a.message_id=m.message_id "
                "ORDER BY a.artifact_id DESC LIMIT 1) AS meta FROM messages m "
                "WHERE m.project_id=? AND (m.message_id=? OR m.parent_id=?)", (project_id, root, root)):
            meta = loads_dict(row["meta"]) if row["meta"] is not None else None
            if row["message_id"] not in redo and meta is not None and not semantic_summary_chunks.row_current(meta):
                kept.append(row["message_id"])
        return kept

    def _write_reseed_tx(self, now, existing, payload, change):
        """Reset attempts for new inputs and retain a capped retry on identical inputs."""
        state = "pending"
        attempts = 0
        if change.input_changed:
            # Manual extensions never cross an input boundary. A replay
            # re-bind alone keeps the per-source automatic revival counter.
            payload.pop("manual_attempt_limit", None)
            payload.pop("retry_command_id", None)
            if change.reset_auto_retry:
                payload.pop("auto_retry", None)
                payload.pop("auto_retry_execution", None)
        else:
            from semantic_runtime import attempt_limit
            attempts = int(existing["attempts"] or 0)
            if existing["state"] in {"failed", "pending"} and attempts >= attempt_limit(payload):
                state = "failed"
        keep_backoff = change.target_growth and not change.input_changed
        next_try = now
        if keep_backoff and type(existing["next_try"]) in (int, float):
            next_try = max(now, existing["next_try"])
        self.db.execute(
            "UPDATE fetch_jobs SET state=?,payload=?,attempts=?,next_try=?,updated_at=?,"
            "reason_code=CASE WHEN ? THEN reason_code END WHERE job_id=?",
            (state, json.dumps(payload, ensure_ascii=False, sort_keys=True),
             attempts, next_try, now, int(state == "failed" or keep_backoff), existing["job_id"]))

    def semantic_seed(self, project_id: int, message_ids: list,
                      origin: dict):
        """Standalone seed for explicit replay — same job shape as the
        ingest path, committed on its own (spec §18.5)."""
        with self.db:
            self.semantic_seed_tx(project_id, message_ids, origin)
