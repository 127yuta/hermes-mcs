"""Persist captured patient messages, attachments and observations on the owning ledger connection."""
import attachment_followups
import hashlib
import json
import math
import os
import sqlite3
import time
from contextlib import suppress
from dataclasses import dataclass
from time import monotonic

import chat_revision_evidence
import inference_baseline
import initial_import_state
from message_observations import only_field_errors
from mcs_util import RETRY_LATER_4XX, html_to_text, loads_dict, valid_hash
from mcs_queries import bound_karte_meta, karte_summary_row, posted_epoch
from notify_outbox_contract import new_messages_key


# Listing and unread capture have different write sets. Both replace the
# same identity fields and clear stale group metadata on a type change.
_PATIENT_IDENTITY_UPDATES = """
    group_id=CASE WHEN patients.project_type IS NOT excluded.project_type
                  THEN NULL ELSE patients.group_id END,
    group_name=CASE WHEN patients.project_type IS NOT excluded.project_type
                    THEN NULL ELSE patients.group_name END,
    project_type=excluded.project_type,
    patient_name=excluded.patient_name,
    disease=excluded.disease,
    station_name=excluded.station_name,
    url=excluded.url,
    karte_id=COALESCE(excluded.karte_id, patients.karte_id)
"""


def _patient_name_for_write(patient, previous):
    """Apply name presence without joining observed and stored components."""
    from mcs_contract import valid_id
    presence = getattr(patient, "patient_name_presence", None)
    if patient.project_type != "medical" or presence is None:
        return patient.patient_name
    observed_id = getattr(patient, "patient_name_karte_id", None)
    incoming_id = getattr(patient, "karte_id", None)
    prior_id = previous["karte_id"] if previous is not None else None
    if valid_id(incoming_id) and observed_id != incoming_id:
        return ""
    # An unverified or different observation must not attach a name to an
    # existing medical ID; archived observations do not update karte_id.
    if valid_id(prior_id) and not valid_id(incoming_id):
        if valid_id(observed_id) and observed_id != prior_id:
            return ""
        if not valid_id(observed_id):
            return ""
    if "missing" not in presence:
        return patient.patient_name
    if any(part in ("null", "empty") for part in presence):
        return ""
    same_scope = (previous is not None and previous["project_type"] == "medical"
                  and valid_id(prior_id) and valid_id(observed_id)
                  and prior_id == observed_id)
    if same_scope and previous["patient_name"]:
        return previous["patient_name"]
    return patient.patient_name


# body_state values meaning "nothing more to fetch" — shared by the
# ledger's job-reconciliation and the walk checkpoint logic
TERMINAL_BODY_STATES = ("full", "deleted")


# Count message IDs before the IN clause collapses duplicates.
ATTACHMENT_PRIORITY_LIMIT = 500


# attachment download failures that retrying the SAME url can never fix
# (a fresh url from the server revives the row — see _save_attachments)
_ATTACH_PERMANENT = frozenset({
    "download_too_large", "url_not_allowed", "download_empty"})


# A relisted file or a rotated download URL starts a fresh attempt.
# Rows withheld by policy or pruned by retention keep their state.
_ATTACHMENT_RESTART = """
    attachments.state='withdrawn'
    OR (attachments.state IN ('pending','failed')
        AND NULLIF(excluded.url,'') IS NOT NULL
        AND excluded.url <> attachments.url)
"""
_UPSERT_ATTACHMENT = f"""
    INSERT INTO attachments (message_id,file_id,name,url,created_at)
    VALUES(?,?,?,?,?)
    ON CONFLICT(message_id,file_id) DO UPDATE SET
      name=COALESCE(NULLIF(excluded.name,''),attachments.name),
      url=COALESCE(NULLIF(excluded.url,''),attachments.url),
      state=CASE WHEN attachments.state='withdrawn' AND ? THEN 'downloaded'
                 WHEN {_ATTACHMENT_RESTART} THEN 'pending'
                 ELSE attachments.state END,
      attempts=CASE WHEN {_ATTACHMENT_RESTART} THEN 0 ELSE attachments.attempts END,
      next_try=CASE WHEN {_ATTACHMENT_RESTART} THEN NULL ELSE attachments.next_try END,
      error=CASE WHEN {_ATTACHMENT_RESTART} THEN NULL ELSE attachments.error END
"""


def attachment_failure_permanent(kind: str) -> bool:
    """Whether a recorded download failure kind can never succeed on the same url:
    _ATTACH_PERMANENT, or a 4xx other than RETRY_LATER_4XX."""
    return (
        kind in _ATTACH_PERMANENT
        or (kind.startswith("http_")
            and kind[5:].isdigit()
            and 400 <= int(kind[5:]) < 500
            and int(kind[5:]) not in RETRY_LATER_4XX))


def message_write_failure_diagnostic(value):
    """Allow only fixed SQLite writer-reservation diagnostics, never exception text."""
    if type(value) is not dict or value.get("phase") != "message_write_reserve":
        return None
    code = value.get("sqlite_errorcode")
    code = code if type(code) is int and 0 < code <= 0x7fffffff else None
    name = value.get("sqlite_errorname")
    primary_names = ("ERROR", "INTERNAL", "PERM", "ABORT", "BUSY", "LOCKED",
                     "NOMEM", "READONLY", "INTERRUPT", "IOERR", "CORRUPT",
                     "NOTFOUND", "FULL", "CANTOPEN", "PROTOCOL", "EMPTY",
                     "SCHEMA", "TOOBIG", "CONSTRAINT", "MISMATCH", "MISUSE",
                     "NOLFS", "AUTH", "FORMAT", "RANGE", "NOTADB", "NOTICE", "WARNING")
    if not (type(name) is str and code is not None
            and any(name == "SQLITE_" + base or name.startswith("SQLITE_" + base + "_")
                    for base in primary_names)
            and getattr(sqlite3, name, None) == code):
        name = None
    return {
        "phase": "message_write_reserve",
        "sqlite_errorcode": code, "sqlite_errorname": name,
        "transaction_open_before": (value.get("transaction_open_before")
                                    if type(value.get("transaction_open_before")) is bool else None),
        **{key: (value.get(key) if type(value.get(key)) in (int, float)
                 and 0 <= value[key] <= 1e20 and math.isfinite(value[key]) else None)
           for key in ("elapsed_s", "at")},
    }


def _observed_ids(messages, *, include_read=False):
    """Use the current observation, since the stored unread flag is sticky."""
    return ([m.message_id for m in messages if include_read or m.is_unread]
            + [r.message_id for m in messages for r in m.replies if include_read or r.is_unread])


@dataclass(frozen=True)
class _MessageChanges:
    """Select the evidence to capture before applying one message update."""

    source_may_change: bool = False
    support_may_change: bool = False
    sender_replaced: bool = False
    body_edited: bool = False

    @classmethod
    def compare(cls, old, message, content_hash, body_text, posted_ts):
        if old is None:
            return cls()
        terminal = message.body_state in TERMINAL_BODY_STATES
        was_terminal = old["body_state"] in TERMINAL_BODY_STATES
        deleted = message.body_state == "deleted"
        hash_changed = old["content_hash"] != content_hash
        state_changed = old["body_state"] != message.body_state
        # A partial response cannot replace a terminal body. Display fields
        # and equivalent timestamp spellings can change its source binding
        # without displacing the underlying clinical evidence.
        body_changed = (terminal or not was_terminal) and (
            hash_changed or state_changed or not deleted and old["body_text"] != body_text)
        support_changed = terminal and (
            old["body_text"] != ("" if deleted else body_text) or deleted and state_changed)
        moved = message.parent_id is not None and message.parent_id != old["parent_id"]
        time_changed = posted_ts is not None and posted_ts != old["posted_at_ts"]
        sender_changed = message.sender_id is not None and message.sender_id != old["sender_id"]
        replaced = bool(sender_changed and old["sender_id"] is not None
                        or old["sender_type"] and message.sender_type and message.sender_type != old["sender_type"])
        attributes_changed = any(getattr(message, field) and getattr(message, field) != old[field]
                                 for field in ("sender_name", "sender_type", "profession", "organization"))
        return cls(
            source_may_change=(body_changed or moved or sender_changed or attributes_changed
                               or time_changed or posted_ts is not None and message.posted_at != old["posted_at"]),
            support_may_change=support_changed or moved or replaced or time_changed,
            sender_replaced=replaced,
            body_edited=terminal and was_terminal and old["content_hash"] is not None and hash_changed)


class LedgerCaptureMixin:
    """Store original capture data while Ledger owns connection and intake transaction lifetime."""

    # Capture freezes the operator's choice before a later setup can enable a chat destination.
    suppress_arrival_notifications = False

    def _save_attachments(self, m, now: float):
        import attachment_ocr
        deleted = m.body_state == "deleted"
        if m.body_state not in TERMINAL_BODY_STATES:
            # Partial observations cannot undo a stored deletion.
            deleted = self.db.execute("SELECT 1 FROM messages WHERE message_id=? AND body_state='deleted'",
                                      (m.message_id,)).fetchone() is not None
        reconcile = deleted or getattr(m, "files_present", False)
        # No rows to add or withdraw. An invalid None must still fail below.
        if not reconcile and m.attachments == []:
            return
        dependencies = attachment_ocr.capture_dependencies_tx(self.db, message_id=m.message_id)
        listed = json.dumps([a.file_id for a in m.attachments])
        if m.attachments:
            self.db.executemany(_UPSERT_ATTACHMENT, self._attachment_rows_tx(m, listed, now))
        # An omitted list cannot withdraw files. A deletion overrides even a
        # partial list. Bind one array so a large post fits SQLite's variable
        # limit, retaining the TEXT comparison used by the file_id column.
        if reconcile:
            self.db.execute("""
              UPDATE attachments SET state='withdrawn'
              WHERE message_id=? AND state != 'withdrawn'
                AND file_id NOT IN (SELECT CAST(value AS TEXT) FROM json_each(?))
            """, (m.message_id, "[]" if deleted else listed))
        attachment_ocr.record_dependencies_tx(self.db, dependencies)

    def _attachment_rows_tx(self, m, listed, now):
        """Look up only relisted paths, then check the actual file as each row is written."""
        withdrawn = dict(self.db.execute("""
            SELECT ids.value,a.local_path FROM json_each(?) ids
            CROSS JOIN attachments a
            WHERE a.message_id=? AND a.file_id=CAST(ids.value AS TEXT)
              AND a.state='withdrawn'
        """, (listed, m.message_id)))
        for attachment in m.attachments:
            # A duplicate in the same response has already been restored.
            path = withdrawn.pop(attachment.file_id, None)
            has_payload = isinstance(path, str) and os.path.isfile(path)
            yield (m.message_id, attachment.file_id, attachment.name, attachment.url, now, has_payload)

    def _save_tree(self, m, new_ids: list, now: float,
                   project_id: int | None = None):
        """One message + its attachments + replies (with their attachments).
        Replies carry files too — a single shared path keeps them from
        silently dropping."""
        expected_project = m.project_id if project_id is None else project_id
        for message in [m, *m.replies]:
            if message.project_id != expected_project:
                raise ValueError("message_project_mismatch")
            if message.parent_id and not message.is_unread \
                    and self._reply_job_unread(message):
                # acknowledged by thread-read before it was stored: the
                # job carries the unread evidence the fetch cannot
                message.is_unread = True
            if self._upsert_message(message):
                new_ids.append(message.message_id)
            self._save_attachments(message, now)
            self._retire_reply_job(message, now)

    def _patient_before_write_tx(self, project_id):
        return self.db.execute(
            "SELECT fetch_reason,project_type,karte_id,is_archived,fetch_state,patient_name "
            "FROM patients WHERE project_id=?", (project_id,)).fetchone()

    def _capture_fetch_state_tx(self, p, previous):
        """A failed intake holds the fetch incomplete and preserves access restrictions."""
        import semantic_intake_unstored
        if not semantic_intake_unstored.has_unstored(self.db, p.project_id):
            return p.fetch_state, p.fetch_reason
        forbidden = p.fetch_state == "forbidden" or previous is not None and previous["fetch_state"] == "forbidden"
        restricted = ("forbidden", "permission_denied", "access_revoked")
        if p.fetch_reason in restricted:
            reason = p.fetch_reason
        elif previous is not None and previous["fetch_reason"] in restricted:
            reason = previous["fetch_reason"]
        else:
            reason = "semantic_intake_unstored"
        return ("forbidden" if forbidden else "incomplete"), reason

    def _write_patient_tx(self, p, previous, now, *, archive_flag=None, fetch=None):
        """Apply the identity and its source changes in the caller's transaction."""
        import inference_dependency_loss as dependency_loss

        karte_id = getattr(p, "karte_id", None)
        karte_changed = previous is not None and karte_id is not None and previous["karte_id"] != karte_id
        old_karte = dependency_loss.capture_current_karte_tx(self.db, p.project_id) if karte_changed else None
        identity = (p.project_id, p.project_type, _patient_name_for_write(p, previous),
                    p.disease, p.station_name, p.url, karte_id)
        if fetch is None:
            # A listing leaves all fetch columns untouched. A missing flag defaults
            # to live only for a new row, so bind the original flag again on update.
            self.db.execute(f"""
              INSERT INTO patients(project_id,project_type,patient_name,disease,
                station_name,url,karte_id,is_archived,last_seen,created_at)
              VALUES(?,?,?,?,?,?,?,COALESCE(?,0),?,?)
              ON CONFLICT(project_id) DO UPDATE SET
                {_PATIENT_IDENTITY_UPDATES},
                is_archived=COALESCE(?, patients.is_archived),
                last_seen=excluded.last_seen
            """, (*identity, archive_flag, now, now, archive_flag))
            restriction_changed = False
        else:
            # The unread endpoint only sees live projects, proving reactivation.
            archive_flag = 0
            state, reason = fetch
            self.db.execute(f"""
              INSERT INTO patients(project_id,project_type,patient_name,disease,
                station_name,url,karte_id,fetch_state,fetch_reason,
                last_complete_fetch,last_seen,created_at)
              VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
              ON CONFLICT(project_id) DO UPDATE SET
                {_PATIENT_IDENTITY_UPDATES},
                fetch_state=excluded.fetch_state,
                fetch_reason=excluded.fetch_reason,
                last_complete_fetch=COALESCE(excluded.last_complete_fetch,
                                             patients.last_complete_fetch),
                last_seen=excluded.last_seen,
                is_archived=0
            """, (*identity, state, reason, now if state == "complete" else None, now, now))
            restriction_changed = (previous is not None and
                                   (previous["fetch_reason"] == "forbidden") != (reason == "forbidden"))
        scope_changed = (previous is not None and (karte_changed or previous["project_type"] != p.project_type
                         or archive_flag is not None and bool(archive_flag) != bool(previous["is_archived"])))
        if scope_changed or (previous is not None and fetch is not None and (
                chat_revision_evidence.restricted(*fetch)
                or chat_revision_evidence.restricted(previous["fetch_state"], previous["fetch_reason"]))):
            chat_revision_evidence.boundary_tx(self.db, p.project_id, now)
        if p.project_type == "group":
            self._update_group_metadata_tx(p)
        if karte_changed and previous["karte_id"] is not None:
            # A -> B -> A without a B fetch would revive A's old original.
            # A non-object boundary is neither a successful GET nor a digest update.
            head = karte_summary_row(self.db, p.project_id)
            if head and bound_karte_meta(head["meta"], karte_id) is not None:
                self.artifact_add_tx("karte_summary", "null", project_id=p.project_id,
                                     meta={"reason": "karte_relinked"})
        if old_karte is not None:
            dependency_loss.record_tx(self.db, old_karte)
        if previous is None or scope_changed or restriction_changed:
            self.bump_inference_source_epoch_tx()

    def save_patient(self, p, notify: dict | None = None,
                     semantic: bool = False,
                     notify_max_age_s: float | None = None,
                     observation_ts: int | None = None) -> list:
        """Whole patient block + optional notify intent in ONE transaction —
        a crash between message save and outbox insert must not be able to
        lose the notification (Oracle B11). notify is a payload template;
        message_ids is filled with the new ids. semantic=True also seeds
        durable semantic-eval jobs for the same messages in the SAME
        commit (INV-06).

        notify_max_age_s drops messages posted more than this many
        seconds ago from the notification (bulk-added patients surface
        as 'unread' with months-old history — those are imported and
        consumed, never announced). A registered initial import also
        silences undated rows. Without that boundary, the age filter
        alone cannot exclude an undated unread post."""
        now = time.time()
        new_ids = []
        invalidated_roots = set()
        with self._intake_transaction(stage="save_patient"):  # commit on success, rollback on exception
            t = monotonic()
            before_semantic = self._semantic_generation_snapshot(
                p.messages, semantic=semantic)
            t = self._tx_stage_mark("sem_snap", t)
            self.db.execute('UPDATE patients SET project_id=project_id WHERE 0')
            previous = self._patient_before_write_tx(p.project_id)
            fetch = self._capture_fetch_state_tx(p, previous)
            t = self._tx_stage_mark("patient_probe", t)
            self._write_patient_tx(p, previous, now, fetch=fetch)
            if previous is None and notify and observation_ts is not None:
                self._start_initial_import_tx(p.project_id, observation_ts, now)
            t = self._tx_stage_mark("patient_write", t)
            for m in p.messages:
                self._save_tree(m, new_ids, now, p.project_id)
            t = self._tx_stage_mark("save_tree", t)
            changed_semantic = (self._semantic_changed_ids(
                before_semantic, invalidated_roots=invalidated_roots)
                                if before_semantic else {})
            # The unread endpoint makes all newly stored posts eligible;
            # previously stored posts are eligible only when THIS fetch
            # still reports them unread (the stored flag is sticky).
            notify_ids = []
            if notify:
                new = set(new_ids)
                previous_unread = [mid for mid in _observed_ids(p.messages) if mid not in new]
                notify_ids = new_ids + self._unnotified(previous_unread)
            t = self._tx_stage_mark("changed_ids", t)
            self._queue_saved_messages_tx(
                p.project_id, new_ids, changed_semantic.get(p.project_id, []),
                notify_ids, notify=notify, semantic=semantic, now=now,
                notify_max_age_s=notify_max_age_s,
                invalidated_roots=invalidated_roots)
            self._tx_stage_mark("queue", t)
        return new_ids

    def _arrival_candidates(self, notify_ids, new_ids, history, *, recent_since, include_replies):
        """Append unannounced recent posts, then other opted-in replies, in ID order."""
        selected = dict.fromkeys(notify_ids)
        if recent_since is not None or include_replies:
            remaining = [mid for mid in new_ids if mid not in selected and mid not in history]
            if remaining:
                rows = self.db.execute("""
                    SELECT message_id FROM messages
                    WHERE message_id IN (SELECT value FROM json_each(:ids)) AND notified_at IS NULL
                      AND (posted_at_ts >= :since OR (:replies AND parent_id IS NOT NULL AND parent_id != 0))
                    ORDER BY CASE WHEN posted_at_ts >= :since THEN 0 ELSE 1 END, message_id
                """, {"ids": json.dumps(remaining), "since": recent_since, "replies": include_replies})
                for row in rows:
                    selected[row[0]] = None
        return list(selected)

    def _queue_saved_messages_tx(self, project_id, new_ids, changed_ids,
                                  notify_ids, *, notify, semantic, now,
                                  notify_max_age_s, invalidated_roots: set | None = None,
                                  late_only: bool = False):
        """Keep notification eligibility and semantic coverage in the save
        transaction for unread, backfill and reply arrivals alike.
        late_only keeps the candidates to notify_ids (save_messages'
        notify_late rows): no recent-read or all-replies widening."""
        if new_ids and notify_max_age_s is not None:
            # Read replies outside the window can be stored without ever becoming intent candidates.
            self.db.execute(
                "UPDATE messages SET notify_age_excluded=1 WHERE message_id IN (SELECT value FROM json_each(?)) "
                "AND posted_at_ts!=0 AND posted_at_ts<?",
                (json.dumps(new_ids), now - notify_max_age_s))
        history = initial_import_state.classify_tx(
            self, project_id, [*new_ids, *changed_ids, *notify_ids], now)
        if history:
            history_updates = history.intersection(new_ids) | history.intersection(changed_ids)
            previous = [mid for mid in notify_ids if mid in history and mid not in history_updates]
            history_updates.update(self._unnotified(previous))
            self._mark_notified(sorted(history_updates), now)
            notify_ids = [mid for mid in notify_ids if mid not in history]
        initial_import_state.refresh_capture_tx(self, project_id, now)
        if not (notify or semantic):
            return
        if self.is_archived(project_id):
            seed_ids = sorted(set(new_ids) | set(changed_ids))
            if semantic and seed_ids:
                self.semantic_seed_tx(project_id, seed_ids, {
                    "source": "history_import", "notification_free": True},
                    invalidated_roots=invalidated_roots)
            return
        origin = {"source": "history_import"}
        if notify:
            origin = {"source": notify.get("source")}
            if self.suppress_arrival_notifications:
                origin["notification_free"] = True
            if not late_only:
                notify_ids = self._arrival_candidates(
                    notify_ids, new_ids, history,
                    recent_since=now - notify_max_age_s if notify_max_age_s is not None else None,
                    include_replies=self.notify_all_replies and notify.get("source") != "discovery")
            notify_ids = self._filter_notify_age(notify_ids, now, notify_max_age_s)
            if notify_ids:
                payload = dict(notify, message_ids=notify_ids)
                event_id = self._outbox_insert_once(
                    "new_messages", project_id, payload,
                    new_messages_key(project_id, notify_ids), suppressed=self.suppress_arrival_notifications)
                if not self.suppress_arrival_notifications:
                    origin["event_id"] = event_id
                self._mark_notified(notify_ids, now)
        if semantic:
            # Every new/changed post is evaluation input, including
            # already-read and age-filtered arrivals. Notification
            # eligibility is separately derived from the origin event.
            seed_ids = sorted(set(new_ids) | set(notify_ids) | set(changed_ids))
            history_seed = [mid for mid in seed_ids if mid in history]
            live_seed = [mid for mid in seed_ids if mid not in history]
            if history_seed:
                history_origin = {"source": "initial_history", "notification_free": True}
                self.semantic_seed_tx(project_id, history_seed, history_origin,
                                      invalidated_roots=invalidated_roots)
            if live_seed:
                self.semantic_seed_tx(project_id, live_seed, origin,
                                      invalidated_roots=invalidated_roots,
                                      _eligible_ids=set() if self.suppress_arrival_notifications else set(notify_ids))

    def _filter_notify_age(self, ids: list, now: float,
                           max_age_s: float | None) -> list:
        """Drop candidates posted more than max_age_s ago and mark them notified.

        A bulk-added patient can surface as 'unread' carrying months-old
        history; those posts are stored and analysed, never announced.
        A newly recognised group's pre-join and undated posts were
        already removed as initial history (initial_import_state) before
        this runs, so an undated post here (posted_at_ts NULL or 0)
        belongs to an established group and cannot be proven old: it is
        kept. Stale ids are marked notified (notify_age_excluded) in the
        SAME commit so a later fetch reporting them unread cannot
        resurrect them. The save transaction applies it to every notify
        path (unread, backfill, reply_job, late arrivals) — an old post
        is equally stale no matter which fetch saw it.
        Caller holds `with self.db`."""
        if not ids or max_age_s is None:
            return ids
        keep = {r["message_id"] for r in self.db.execute(
            "SELECT message_id FROM messages WHERE message_id IN (SELECT value FROM json_each(?)) "
            "AND (posted_at_ts IS NULL OR posted_at_ts=0 OR posted_at_ts >= ?)",
            (json.dumps(ids), now - max_age_s))}
        stale = [i for i in ids if i not in keep]
        self._mark_notified(stale, now, age_excluded=True)
        return [i for i in ids if i in keep]

    def _posted_after(self, ids: list, ts: float) -> list:
        """Of ids, the rows with a known posted_at_ts strictly after ts."""
        return [r[0] for r in self.db.execute(
            "SELECT message_id FROM messages WHERE message_id IN (SELECT value FROM json_each(?)) "
            "AND posted_at_ts > ?", (json.dumps(ids), ts))]

    def _unnotified(self, ids: list) -> list:
        """Of caller-selected candidates, return rows never notified.
        Caller holds `with self.db`."""
        if not ids:
            return []
        return [r["message_id"] for r in self.db.execute(
            "SELECT message_id FROM messages WHERE notified_at IS NULL "
            "AND message_id IN (SELECT value FROM json_each(?)) ORDER BY message_id", (json.dumps(ids),))]

    def _mark_notified(self, ids: list, now: float, *, age_excluded=False):
        """Caller holds `with self.db` — same commit as the outbox intent,
        so a crash cannot produce a notified-but-unqueued message."""
        if not ids:
            return
        age_flag = ",notify_age_excluded=1" if age_excluded else ""
        self.db.execute(
            f"UPDATE messages SET notified_at=?{age_flag} WHERE message_id IN (SELECT value FROM json_each(?))",
            (now, json.dumps(ids)))

    def save_messages(self, msgs, project_id: int | None = None,
                      notify: dict | None = None,
                      semantic: bool = False,
                      notify_max_age_s: float | None = None,
                      notify_all_new: bool = False,
                      notify_new_after_ts: float | None = None,
                      notify_late: bool = False) -> list:
        """Backfill path: upsert messages (+reply attachments) without
        touching patient fetch_state. Optional notify intent lands in the
        same transaction. Returns ids of newly-inserted messages.
        notify_max_age_s drops stale posts from the intent (bulk-added
        patients carry months-old unread history).
        notify_all_new widens notification eligibility from this fetch's
        unread posts to every newly-stored row — used by the self-post
        probe, whose whole point is catching posts the unread set can
        never contain (own posts are is_unread=0 by definition).
        With notify_max_age_s, newly stored read posts with a known
        recent timestamp also qualify through the shared save gate.
        notify_all_replies on the ledger includes read replies within the age bound only when this call supplies a notify template.
        notify_new_after_ts widens eligibility like notify_all_new, but
        only to new rows posted strictly after it (a page-limited
        self-post probe's cutoff; older history stays quiet).
        notify_late (reconcile and quiet history walks, no notify template)
        announces newly stored rows from the group's first observation
        onward within a configured notification window, even out of order.
        Without a cohort or age bound, only rows newer than the patient's
        newest stored post qualify."""
        if not isinstance(msgs, (list, tuple)):
            msgs = list(msgs)
        new_ids = []
        now = time.time()
        late_after = None
        if notify_late and project_id and notify is None:
            cohort = (initial_import_state.load(self.db, project_id)
                      if notify_max_age_s is not None else None)
            # The cohort includes its boundary second; _posted_after is strict.
            late_after = cohort["boundary_ts"] - 1 if cohort else self.high_watermark(project_id) or None
        invalidated_roots = set()
        with self._intake_transaction(stage="save_messages"):
            t = monotonic()
            before_semantic = self._semantic_generation_snapshot(
                msgs, semantic=semantic)
            t = self._tx_stage_mark("sem_snap", t)
            for m in msgs:
                self._save_tree(m, new_ids, now, project_id)
            t = self._tx_stage_mark("save_tree", t)
            changed_semantic = (self._semantic_changed_ids(
                before_semantic, invalidated_roots=invalidated_roots)
                                if before_semantic else {})
            t = self._tx_stage_mark("changed_ids", t)
            if project_id:
                late = (self._posted_after(new_ids, late_after)
                        if late_after is not None and new_ids else [])
                if late:
                    notify = {"source": "history"}
                    notify_ids = self._unnotified(late)
                elif notify:
                    # Discovery also covers posts stored by a prior quiet import.
                    observed = _observed_ids(msgs, include_read=notify.get("source") == "discovery")
                    if notify_all_new:
                        observed.extend(new_ids)
                    elif notify_new_after_ts is not None and new_ids:
                        observed.extend(self._posted_after(new_ids, notify_new_after_ts))
                    notify_ids = self._unnotified(observed)
                else:
                    notify_ids = []
                self._queue_saved_messages_tx(
                    project_id, new_ids, changed_semantic.get(project_id, []),
                    notify_ids, notify=notify, semantic=semantic, now=now,
                    notify_max_age_s=notify_max_age_s,
                    invalidated_roots=invalidated_roots,
                    late_only=bool(late))
                self._tx_stage_mark("queue", t)
            else:
                # init_data saves mixed projects without requesting individual notifications.
                grouped = {}
                remaining = set(new_ids)
                for message in msgs:
                    for row in [message, *message.replies]:
                        ids, added = grouped.setdefault(row.project_id, ([], []))
                        ids.append(row.message_id)
                        if row.message_id in remaining:
                            remaining.remove(row.message_id)
                            added.append(row.message_id)
                for pid, (ids, added) in grouped.items():
                    self._queue_saved_messages_tx(
                        pid, added, changed_semantic.get(pid, []),
                        ids, notify=None, semantic=semantic, now=now,
                        notify_max_age_s=notify_max_age_s,
                        invalidated_roots=invalidated_roots)
                self._tx_stage_mark("queue", t)
        return new_ids

    def save_thread_replies(self, replies: list, project_id: int,
                            notify: dict | None = None,
                            semantic: bool = False,
                            notify_max_age_s: float | None = None) -> list:
        """Reply-job drain path: persist a fetched thread's replies AND
        reconcile their reply-job states in the SAME commit (Oracle F05).
        A reply whose body is now terminal retires its queued job (a
        burnt-out one would otherwise block floor certification forever);
        a still-incomplete reply reserves a durable retry.
        notify_max_age_s drops stale replies from the intent — a thread
        drained for a bulk-added patient can carry months-old unread
        replies that must not announce. New read replies with a known
        timestamp inside the bound also qualify for notification;
        notify_all_replies also respects that bound."""
        if not isinstance(replies, (list, tuple)):
            replies = list(replies)
        new_ids = []
        now = time.time()
        invalidated_roots = set()
        with self._intake_transaction(stage="save_thread_replies"):
            before_semantic = self._semantic_generation_snapshot(
                replies, semantic=semantic)
            for m in replies:
                self._save_tree(m, new_ids, now, project_id)
                if m.body_state in TERMINAL_BODY_STATES:
                    continue  # _save_tree already retired its reply job.
                # An incomplete fetch can still leave a terminal stored body.
                st = self.db.execute(
                    "SELECT body_state s FROM messages WHERE message_id=?",
                    (m.message_id,)).fetchone()
                if st and st["s"] in TERMINAL_BODY_STATES:
                    self._retire_reply_job_id(project_id, m.message_id, now)
                else:
                    # never revive a failed sibling: two replies the
                    # thread API keeps returning as snippets would
                    # otherwise reset each other's attempts forever and
                    # pending_reply_jobs could never reach 0
                    self.job_add_tx("reply", project_id, m.message_id,
                                     parent_id=m.parent_id,
                                     revive_failed=False)
            changed_semantic = (self._semantic_changed_ids(
                before_semantic, invalidated_roots=invalidated_roots)
                                if before_semantic else {})
            notify_ids = (self._unnotified(
                [m.message_id for m in replies if m.is_unread]) if notify else [])
            self._queue_saved_messages_tx(
                project_id, new_ids, changed_semantic.get(project_id, []),
                notify_ids, notify=notify, semantic=semantic, now=now,
                notify_max_age_s=notify_max_age_s,
                invalidated_roots=invalidated_roots)
        return new_ids

    def _reserve_message_writer(self):
        """Reserve the intake writer while preserving fixed SQLite failure diagnostics."""
        # A zero-row write reserves the writer without committing caller work.
        started = transaction_open = None
        with suppress(Exception):
            transaction_open = self.db.in_transaction
            started = monotonic()
        try:
            self.db.execute("UPDATE messages SET message_id=message_id WHERE 0")
        except sqlite3.Error as exc:
            with suppress(Exception):  # Diagnostic failure must preserve the original exception.
                exc._mcs_message_write_failure = message_write_failure_diagnostic({
                    "phase": "message_write_reserve",
                    "sqlite_errorcode": getattr(exc, "sqlite_errorcode", None),
                    "sqlite_errorname": getattr(exc, "sqlite_errorname", None),
                    "transaction_open_before": transaction_open,
                    "elapsed_s": None if started is None else monotonic() - started,
                    "at": time.time(),
                })
            raise

    def _upsert_message(self, m) -> int:
        """Returns 1 if newly inserted. Never downgrades a stored 'full' body
        to a later 'snippet'."""
        now = time.time()
        chash = hashlib.sha256((m.body_html or "").encode()).hexdigest()
        self._reserve_message_writer()
        existing = self.db.execute(
            "SELECT * FROM messages WHERE message_id=?",
            (m.message_id,)).fetchone()
        if existing is not None and existing["project_id"] != m.project_id:
            raise ValueError("message_project_mismatch")
        import inference_dependency_loss as dependency_loss
        body_text = html_to_text(m.body_html)
        # An unparseable date cannot replace an authoritative stored epoch.
        posted_ts = posted_epoch(m.posted_at)
        changes = _MessageChanges.compare(existing, m, chash, body_text, posted_ts)
        old_binding = (dependency_loss.source_binding(self.db, m.project_id, m.message_id)
                       if changes.source_may_change else None)
        old_support = (dependency_loss.support_binding(self.db, m.project_id, m.message_id)
                       if changes.support_may_change else None)
        old_extract = (inference_baseline.current_extraction(self.db, m.project_id, m.message_id)
                       if changes.source_may_change else None)
        old_origin = None
        old_dependencies = None
        if changes.source_may_change and valid_hash(existing["content_hash"]):
            revision = self.db.execute(
                "SELECT COALESCE(MAX(seq),1) FROM message_revisions WHERE message_id=?",
                (m.message_id,)).fetchone()[0]
            old_origin = {"message_id": m.message_id, "source_key": m.message_id,
                          "content_hash": existing["content_hash"], "binding": old_binding,
                          "revision": revision}
            if changes.support_may_change:
                old_dependencies = dependency_loss.capture_tx(self.db, m.project_id, m.message_id)
        import attachment_ocr
        ocr_dependencies = (attachment_ocr.capture_dependencies_tx(self.db, message_id=m.message_id)
                            if changes.source_may_change else [])

        witnesses = []
        gap = chat_revision_evidence.eligible_gap(old_dependencies["gaps"]) if old_dependencies else None
        if gap or m.body_state == "deleted":
            # Include writer, evidence, and commit failures in the existing unstored retry path.
            self._intake_hold_touched = True
        if m.body_state == "deleted":
            chat_revision_evidence.clear_tx(self.db, m.project_id, m.message_id)
        self._write_message_tx(m, now, posted_ts, body_text, chash)
        self._save_message_metadata(m, source="capture", now=now, body_changed=changes.body_edited)
        if changes.source_may_change and old_binding != dependency_loss.source_binding(
                self.db, m.project_id, m.message_id):
            self._append_message_revision_tx(existing, now)
            if old_dependencies is not None and (
                    changes.sender_replaced
                    or old_support != dependency_loss.support_binding(self.db, m.project_id, m.message_id)):
                if not any(old_dependencies.get(field) for field in ("records", "gaps", "observed")):
                    # No earlier clinical body exists to lose (empty/deleted source).
                    old_dependencies["observed"] = [{**old_origin, "kind": "empty_source", "artifact_id": None}]
                dependency_loss.record_tx(self.db, old_dependencies)
                if gap and m.body_state != "deleted":
                    chat_revision_evidence.retain_tx(self.db, existing, gap, now)
            elif old_origin is not None:
                dependency_loss.equivalent_tx(self.db, m.project_id, m.message_id, old_origin)
            if old_extract is not None:
                witnesses.extend(inference_baseline.retain_extraction_tx(self.db, m.project_id, old_extract))
            witnesses.extend(self._invalidate_message_derivatives_tx(m.message_id, m.project_id))
        if existing is not None and (changes.body_edited or (
                m.body_state in TERMINAL_BODY_STATES and existing["body_state"] != m.body_state)):
            initial_import_state.dirty_source_tx(self.db, m.project_id, m.message_id, now)
        if m.body_state == "full":
            chat_revision_evidence.observed_full_tx(self.db, m.project_id, m.message_id, now)
        attachment_ocr.record_dependencies_tx(self.db, ocr_dependencies)
        for witness in witnesses:
            inference_baseline.verify_tx(self.db, witness)
        return int(existing is None)

    def _write_message_tx(self, m, now, posted_ts, body_text, chash):
        """Adopt observed fields, retaining a hydrated body on a partial fetch."""
        written = self.db.execute("""
          INSERT INTO messages(message_id,project_id,parent_id,sender_id,
            sender_name,sender_type,profession,organization,posted_at,
            posted_at_ts,is_unread,body_html,body_text,body_state,
            content_hash,reply_count,first_seen,updated_seen,notify_age_excluded)
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0)
          ON CONFLICT(message_id) DO UPDATE SET
            -- history/snippet responses may omit metadata; keep the
            -- authoritative values already hydrated in the ledger.
            parent_id=COALESCE(excluded.parent_id, messages.parent_id),
            sender_id=COALESCE(excluded.sender_id, messages.sender_id),
            sender_name=CASE
              WHEN excluded.sender_name != '' THEN excluded.sender_name
              ELSE messages.sender_name END,
            sender_type=CASE
              WHEN excluded.sender_type != '' THEN excluded.sender_type
              ELSE messages.sender_type END,
            profession=CASE
              WHEN excluded.profession != '' THEN excluded.profession
              ELSE messages.profession END,
            organization=CASE
              WHEN excluded.organization != '' THEN excluded.organization
              ELSE messages.organization END,
            posted_at=CASE
              WHEN excluded.posted_at_ts IS NOT NULL THEN excluded.posted_at
              ELSE messages.posted_at END,
            body_html=CASE
              WHEN excluded.body_state='deleted' THEN ''
              WHEN excluded.body_state='full' THEN excluded.body_html
              WHEN messages.body_state IN ('full','deleted') THEN messages.body_html
              ELSE excluded.body_html END,
            body_text=CASE
              WHEN excluded.body_state='deleted' THEN ''
              WHEN excluded.body_state='full' THEN excluded.body_text
              WHEN messages.body_state IN ('full','deleted') THEN messages.body_text
              ELSE excluded.body_text END,
            body_state=CASE
              WHEN excluded.body_state='deleted' THEN 'deleted'
              WHEN excluded.body_state='full' THEN 'full'
              WHEN messages.body_state IN ('full','deleted') THEN messages.body_state
              ELSE excluded.body_state END,
            is_unread=MAX(COALESCE(messages.is_unread,0),
                          COALESCE(excluded.is_unread,0)),
            posted_at_ts=COALESCE(excluded.posted_at_ts,
                                  messages.posted_at_ts),
            content_hash=CASE
              WHEN excluded.body_state='deleted' THEN excluded.content_hash
              WHEN excluded.body_state='full' THEN excluded.content_hash
              WHEN messages.body_state IN ('full','deleted') THEN messages.content_hash
              ELSE excluded.content_hash END,
            reply_count=excluded.reply_count,
            updated_seen=excluded.updated_seen
        """, (m.message_id, m.project_id, m.parent_id, m.sender_id,
              m.sender_name, m.sender_type, m.profession, m.organization,
              m.posted_at, posted_ts, int(bool(m.is_unread)),
              m.body_html, body_text, m.body_state, chash, m.reply_count,
              now, now))
        if written.rowcount != 1:
            raise sqlite3.DatabaseError("message_write_unverified")

    def _append_message_revision_tx(self, previous, now):
        """Record adopted occurrences only. A legacy body without a hash cannot be attested."""
        mid = previous["message_id"]
        current = self.db.execute(
            "SELECT content_hash,body_state,body_text FROM messages WHERE message_id=?", (mid,)).fetchone()
        if not valid_hash(current["content_hash"]):
            return

        def state(row):
            return row["body_state"] or ("full" if row["body_text"] else "unknown")

        if valid_hash(previous["content_hash"]):
            self.db.execute(
                "INSERT OR IGNORE INTO message_revisions "
                "(message_id,seq,content_hash,prev_content_hash,body_state,observed_at) VALUES(?,1,?,NULL,?,?)",
                (mid, previous["content_hash"], state(previous), previous["first_seen"] or now))
        last = self.db.execute(
            "SELECT seq,content_hash FROM message_revisions WHERE message_id=? ORDER BY seq DESC LIMIT 1",
            (mid,)).fetchone()
        self.db.execute(
            "INSERT INTO message_revisions "
            "(message_id,seq,content_hash,prev_content_hash,body_state,observed_at) VALUES(?,?,?,?,?,?)",
            (mid, last["seq"] + 1 if last else 1, current["content_hash"],
             last["content_hash"] if last else None, state(current), now))

    def _invalidate_message_derivatives_tx(self, message_id, project_id):
        """Retire stale per-message extractions separately from thread projections."""
        invalidation_scope = (
            "WHERE message_id=? AND (project_id=? OR project_id IS NULL) AND kind IN "
            "('extract_v1','extract_llm','extract_llm_chunk','semantic_source_manifest',"
            "'semantic_extraction_chunk','patient_context_scan_v1','patient_context_scan_chunk_v1',"
            "'patient_context_scan_rescan_v1','patient_context_scan_rescan_chunk_v1') "
            "AND CASE WHEN json_valid(meta) THEN json_type(meta)='object' "
            "AND json_extract(meta,'$.invalidated') IS NOT 1 END")
        # Intake often has only thread projections. Avoid a no-op UPDATE
        # of the artifact store for every member of those same threads.
        if not self.db.execute("SELECT 1 FROM artifacts " + invalidation_scope + " LIMIT 1",
                               (message_id, project_id)).fetchone():
            return []
        witnesses = inference_baseline.retain_message_tx(self.db, project_id, message_id)
        self.db.execute("UPDATE artifacts SET meta=json_set(meta,'$.invalidated',json('true')) "
                        + invalidation_scope, (message_id, project_id))
        return witnesses

    def _save_message_metadata(self, m, *, source, now, body_changed=False) -> bool:
        metadata = {k: v for k, v in getattr(m, "metadata", {}).items()
                    if k != initial_import_state.META_KEY}
        errors = getattr(m, "metadata_errors", [])
        if (not metadata and not errors and source == "capture"
                and not body_changed):
            return False
        row = self.db.execute(
            "SELECT content,last_error FROM message_metadata WHERE message_id=? AND source=?",
            (m.message_id, source)).fetchone()
        stored = loads_dict(row["content"]) if row else {}
        content = stored or {}
        if row and source == "capture" and stored is None:
            active = self.db.execute(
                "SELECT 1 FROM patients p JOIN messages m ON m.project_id=p.project_id "
                "WHERE m.message_id=? AND p.initial_import IS NOT NULL", (m.message_id,)).fetchone()
            if active:
                raise ValueError("initial_import_membership_invalid")
        if body_changed:
            # a field this capture did not re-observe belongs to the earlier
            # body; keeping it under the new checked_at would re-bind it
            content = {k: v for k, v in content.items()
                       if k in metadata or k == initial_import_state.META_KEY}
        # observed_at marks when this value was first seen: unread posts
        # are re-captured every tick, and refreshing an unchanged value
        # would re-render cards and recount digests each time.
        changed = {key: {"value": value, "observed_at": now}
                   for key, value in metadata.items()
                   if not (isinstance(content.get(key), dict)
                           and content[key].get("value") == value)}
        content.update(changed)
        self.db.execute("""
          INSERT INTO message_metadata(message_id,source,content,checked_at,last_error)
          VALUES(?,?,?,?,?) ON CONFLICT(message_id,source) DO UPDATE SET
            content=excluded.content,checked_at=excluded.checked_at,
            last_error=excluded.last_error
        """, (m.message_id, source, json.dumps(content, ensure_ascii=False),
              now, ",".join(errors) or None))
        # Recovery can change the stamp row even if the saved counts match.
        return "reactions" in changed or bool(
            "reactions" in metadata and row and row["last_error"]
            and not only_field_errors(str(row["last_error"]).split(",")))

    def save_metadata_shadow(self, m, *, error=None, publish=False) -> bool:
        """Save refresh observations and report whether published reactions changed.

        publish=True also writes a successful refresh to capture in the
        same transaction, including fields that validated while another
        field was invalid (the bad one is recorded as invalid); a failed
        fetch or an invalid reactions field never touches capture."""
        row = self.db.execute(
            "SELECT project_id FROM messages WHERE message_id=?", (m.message_id,)).fetchone()
        if row is None or row["project_id"] != m.project_id:
            raise ValueError("message_project_mismatch")
        if error is not None:
            from types import SimpleNamespace
            m = SimpleNamespace(message_id=m.message_id, metadata={}, metadata_errors=[error])
        now = time.time()
        with self.db:
            self._save_message_metadata(m, source="shadow", now=now)
            if publish is True and error is None and only_field_errors(getattr(m, "metadata_errors", [])):
                return self._save_message_metadata(m, source="capture", now=now)
        return False

    def save_reaction_actors(self, message_id, rows, complete, *, error=None, now=None):
        """Merge a complete walk into the kept actor history.

        Retention is unlimited (#22-D3, 2026-10-03): a present actor keeps
        its first observed_at and gets its current name, an actor missing
        from a complete walk is marked removed_at (never deleted), and a
        re-press clears it. An incomplete walk records checked_at /
        last_error only — a partial list never proves a cancellation."""
        now = time.time() if now is None else now
        with self.db:
            if complete is True:
                seen = [(r["actor_id"], r["reaction_type"]) for r in rows]
                self.db.executemany("""
                  INSERT INTO message_reaction_actors(
                    message_id,actor_id,reaction_type,profession,observed_at,
                    actor_name,organization,removed_at)
                  VALUES(?,?,?,?,?,?,?,NULL)
                  ON CONFLICT(message_id,actor_id,reaction_type) DO UPDATE SET
                    profession=excluded.profession,
                    actor_name=COALESCE(excluded.actor_name,actor_name),
                    organization=COALESCE(excluded.organization,organization),
                    observed_at=CASE WHEN removed_at IS NULL THEN observed_at
                                     ELSE excluded.observed_at END,
                    removed_at=NULL""", [
                    (message_id, r["actor_id"], r["reaction_type"],
                     r.get("profession") or None, now, r.get("name") or None,
                     r.get("organization") or None) for r in rows])
                # Keep SQLite's original error for invalid row types.
                seen = set(seen)
                for actor, kind in self.db.execute(
                        "SELECT actor_id,reaction_type FROM message_reaction_actors "
                        "WHERE message_id=? AND removed_at IS NULL",
                        (message_id,)).fetchall():
                    if (actor, kind) not in seen:
                        self.db.execute(
                            "UPDATE message_reaction_actors SET removed_at=? WHERE "
                            "message_id=? AND actor_id=? AND reaction_type=?",
                            (now, message_id, actor, kind))
            self.db.execute("""
              INSERT INTO message_reaction_actor_fetch(
                message_id,complete_at,checked_at,last_error) VALUES(?,?,?,?)
              ON CONFLICT(message_id) DO UPDATE SET
                complete_at=COALESCE(excluded.complete_at,complete_at),
                checked_at=excluded.checked_at,last_error=excluded.last_error
            """, (message_id, now if complete is True else None, now,
                  None if complete is True else (error or "incomplete")))

    def attachment_saved(self, attachment_id: int, path: str,
                         nbytes: int, sha256: str, semantic: bool = False,
                         followup: bool = True):
        with self.db:
            import attachment_ocr
            self.db.execute("UPDATE attachments SET attachment_id=attachment_id WHERE 0")
            dependencies = attachment_ocr.capture_dependencies_tx(self.db, attachment_id=attachment_id)
            row = self.db.execute(
                "SELECT m.project_id,m.message_id,COALESCE(m.parent_id,m.message_id) root "
                "FROM attachments a "
                "JOIN messages m ON m.message_id=a.message_id WHERE attachment_id=?",
                (attachment_id,)).fetchone()
            before = (self._semantic_message_fingerprint(
                row["project_id"], row["message_id"])
                if row and (semantic or self._needs_semantic_source_tracking()) else None)
            now = time.time()
            self.db.execute("""
              UPDATE attachments SET local_path=?,bytes=?,sha256=?,
                state='downloaded',downloaded_at=?,error=NULL
              WHERE attachment_id=?
            """, (path, nbytes, sha256, now, attachment_id))
            attachment_ocr.record_dependencies_tx(self.db, dependencies)
            if row and before is not None and before != self._semantic_message_fingerprint(
                    row["project_id"], row["message_id"]):
                invalidated_roots = set()
                for root in self._message_thread_roots(
                        row["project_id"], row["message_id"], row["root"]):
                    self._invalidate_thread_projections(
                        row["project_id"], root, invalidated_roots=invalidated_roots)
                if semantic:
                    self.semantic_seed_tx(row["project_id"], [row["message_id"]],
                                           {"source": "attachment"})
            if row and followup:
                attachment_followups.enqueue_downloaded_attachment_followup_tx(
                    self.db, attachment_id, row["project_id"], row["message_id"], now)

    def attachment_failed(self, attachment_id: int, kind: str,
                          retry_in: float = 900, max_attempts: int = 6,
                          semantic: bool = False):
        """Classified failure recording (F11). PERMANENT kinds (4xx other
        than RETRY_LATER_4XX, oversize, policy blocks) can never succeed on the
        same url -> 'failed' now; a fresh signed url on re-save revives
        the row (see _save_attachments). Transient kinds back off to the
        attempt cap as before."""
        permanent = attachment_failure_permanent(kind)
        with self.db:
            import attachment_ocr
            self.db.execute("UPDATE attachments SET attachment_id=attachment_id WHERE 0")
            dependencies = attachment_ocr.capture_dependencies_tx(self.db, attachment_id=attachment_id)
            source = self.db.execute(
                "SELECT m.project_id,m.message_id,a.state,"
                "COALESCE(m.parent_id,m.message_id) root FROM attachments a "
                "JOIN messages m ON m.message_id=a.message_id WHERE attachment_id=?",
                (attachment_id,)).fetchone() if (
                    semantic or self._needs_semantic_source_tracking()) else None
            self.db.execute("""
              UPDATE attachments SET attempts=attempts+1,next_try=?,error=?,
                state=CASE WHEN ? OR attempts+1>=? THEN 'failed'
                           ELSE 'pending' END
              WHERE attachment_id=?
            """, (time.time() + retry_in, kind[:80], permanent,
                  max_attempts, attachment_id))
            attachment_ocr.record_dependencies_tx(self.db, dependencies)
            if source:
                state = self.db.execute("SELECT state FROM attachments WHERE attachment_id=?",
                                        (attachment_id,)).fetchone()[0]
                if state != source["state"]:
                    invalidated_roots = set()
                    for root in self._message_thread_roots(
                            source["project_id"], source["message_id"], source["root"]):
                        self._invalidate_thread_projections(
                            source["project_id"], root, invalidated_roots=invalidated_roots)
                    if semantic:
                        self.semantic_seed_tx(source["project_id"], [source["message_id"]],
                                               {"source": "attachment"})

    def attachments_due(self, limit: int = 50,
                        priority_mids: list[int] | None = None) -> list:
        """priority_mids: message_ids whose attachments jump the queue —
        unsent notify events need their files before flush() posts."""
        prio = [m for m in (priority_mids or []) if type(m) is int][:ATTACHMENT_PRIORITY_LIMIT]
        if not prio:
            return self.db.execute("""
              SELECT attachment_id,message_id,file_id,name,url FROM attachments
              WHERE state='pending' AND url != ''
                AND COALESCE(next_try,0) <= ?
              ORDER BY attachment_id LIMIT ?
            """, (time.time(), limit)).fetchall()
        ph = ",".join("?" * len(prio))
        return self.db.execute(f"""
          SELECT attachment_id,message_id,file_id,name,url FROM attachments
          WHERE state='pending' AND url != ''
            AND COALESCE(next_try,0) <= ?
          ORDER BY CASE WHEN message_id IN ({ph}) THEN 0 ELSE 1 END,
            attachment_id LIMIT ?
        """, (time.time(), *prio, limit)).fetchall()
