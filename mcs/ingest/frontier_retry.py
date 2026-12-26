"""Bound repeat reads only for unlisted rooms with paired, first-page 404s or 403s.

A room still missing after REVIEW_STRIKES paired observations is set aside for a
person to check: the paired walk no longer reads it or counts it as unfinished. It
is reported as unread under ``frontier_review`` until it is listed again or its
patient is archived. A review hold that still stands after ARCHIVE_GRACE_S is
archived by ``archive_expired`` — access withdrawn that long is a decision, not an
accident, and a re-listing un-archives it again. Nothing here deletes its posts.

Only a paired GONE answer advances a room's count, and only a listing or a successful
read clears it. A tick that does not observe the room (the walk's deadline, an outage
catch-up, an empty listing, --no-backfill, a long pause) leaves the count as it was,
and so does a different failure (429, 5xx, a partial walk). From STRIKES on, the job
drains leave the room's history_head and reconcile jobs alone until a listing or a
successful read clears it, instead of re-reading the failure (held_rooms).

The recheck does not depend on self_posts: without the self-post probe, backfill
probes the latest post itself, only for rooms already recorded, so it never starts
a count but keeps advancing or clearing the ones that exist."""
import json
import sqlite3

from mcs_contract import UnreadSnapshot, valid_id
from mcs_util import loads_dict

KIND = "frontier_missing_retry_v1"
STRIKES = 3
WAIT_S = 2 * 3600
# STRIKES observed GONE answers, then one recheck per WAIT_S. The walk visits each room once
# every ceil(rooms / WALK_TICK_CAP) ticks, so a recheck comes at the first visit after
# WAIT_S: at least a day of them, longer when a walk cycle exceeds WAIT_S.
REVIEW_STRIKES = STRIKES + 12
# A review hold this old is archived automatically: the warning has been on the
# board for days and re-invitation restores everything, so waiting longer only
# keeps a room nobody can read in the active lists.
# What a room the listing no longer names may answer on both its latest-post probe and
# its first history page to advance the count. 404: the room is gone. "forbidden" 403:
# the adapter re-checked the session and it is valid, so access to this room was
# withdrawn. Neither resolves by retrying, so both reach review after REVIEW_STRIKES.
# 429 and 5xx are transient and keep the count. A 403 whose session check fails is
# raised as SessionExpired and replays the stage after a re-login, so it is never seen here.
GONE = frozenset({("http_error", 404), ("forbidden", 403)})
ARCHIVE_GRACE_S = 3 * 86400


def _listed_ids(snapshot):
    return {p.project_id for group in (snapshot.listed_patients, snapshot.patients) for p in group}


def listed_rooms(snapshot):
    """Only a complete listing is positive evidence of a room's return."""
    if (isinstance(snapshot, UnreadSnapshot) and valid_id(snapshot.timestamp) and snapshot.listed_patients
            and all(valid_id(p.project_id) for p in snapshot.listed_patients)):
        return _listed_ids(snapshot)
    return set()


# The paired failure kinds a record can carry as its third element. "forbidden" means
# the adapter re-checked the session and access to this room was withdrawn (403: the
# account was removed from the room); "http_error" is the room's 404 (the room itself
# is gone). Records written before the kind was kept have only count and date.
GONE_KINDS = frozenset(kind for kind, _ in GONE)


def _previous(row, listed):
    """Valid records of rooms the listing does not name, as ``{pid: (count, at, kind)}``."""
    previous = {}
    stored = loads_dict(row["content"]) if row else None
    for pid, entry in (stored or {}).items():
        if not (pid.isascii() and pid.isdecimal() and len(pid) <= 19
                and valid_id(int(pid)) and str(int(pid)) == pid
                and isinstance(entry, list) and len(entry) in (2, 3)):
            continue
        count, at = entry[0], entry[1]
        kind = entry[2] if len(entry) == 3 else None
        if (type(count) is int and 1 <= count <= REVIEW_STRIKES and valid_id(at)
                and (kind is None or (isinstance(kind, str) and kind in GONE_KINDS))
                and int(pid) not in listed):
            previous[int(pid)] = (count, at, kind)
    return previous


def _review(previous):
    return sorted(pid for pid, (count, _, _kind) in previous.items() if count == REVIEW_STRIKES)


def _review_reasons(previous):
    """``{pid: kind}`` of the review holds whose paired failure kind is known."""
    return {pid: kind for pid, (count, _at, kind) in previous.items()
            if count == REVIEW_STRIKES and kind is not None}


def held_rooms(ledger):
    """Rooms from STRIKES on: their history_head and reconcile jobs would only re-read
    the same failure, so they wait until the paired walk clears the room."""
    row = ledger.db.execute(
        "SELECT content FROM artifacts WHERE kind=? ORDER BY artifact_id DESC LIMIT 1",
        (KIND,)).fetchone()
    return {pid for pid, (count, _, _kind) in _previous(row, set()).items() if count >= STRIKES}


# One record per transition, including a fresh one after a room is restored.
ARCHIVE_KIND = "frontier_auto_archive_v1"


def _latest_retry(db):
    return db.execute(
        "SELECT artifact_id,content FROM artifacts WHERE kind=? ORDER BY artifact_id DESC LIMIT 1",
        (KIND,)).fetchone()


def _room_failure(error):
    # A single value can fail even with SQLITE_ERROR (e.g. integer overflow).
    # Lock, I/O, interrupt and other connection-wide errors must abort the batch.
    code = getattr(error, "sqlite_errorcode", None)
    if code is None:
        return not isinstance(error, (MemoryError, OSError))
    return code & 0xff in (sqlite3.SQLITE_CONSTRAINT, sqlite3.SQLITE_ERROR,
                           sqlite3.SQLITE_MISMATCH, sqlite3.SQLITE_TOOBIG)


def archive_expired(ledger, now, result=None) -> list:
    """Archive every room whose review hold is at least ARCHIVE_GRACE_S old, and drop its
    record: an archived room needs none (the walk no longer visits it). ``now`` is the
    collecting tick's snapshot time, the same clock the strikes were counted on.
    A room re-listed afterwards is un-archived by discovery, so nothing here is a
    one-way door. Rooms that error out keep their record for the next tick.
    Each archived room leaves one ARCHIVE_KIND artifact with the paired failure kind
    its hold recorded, so the notification can tell a removal (403) from a deletion (404)."""
    db = ledger.db
    row = _latest_retry(db)
    expired = {pid: kind for pid, (count, at, kind) in _previous(row, set()).items()
               if count == REVIEW_STRIKES and now - at >= ARCHIVE_GRACE_S}
    if not expired:
        return []
    if db.in_transaction:
        raise RuntimeError("frontier_archive_transaction_open")

    entries = loads_dict(row["content"]) or {}
    cleared = set()
    archived = []
    errors = []
    event_error = None
    with db:
        db.execute("BEGIN IMMEDIATE")
        # Both the latest id and its content must still match the observation.
        current = _latest_retry(db)
        if current != row:
            if result is not None:
                latest = _previous(current, set())
                result["frontier_review"] = _review(latest)
                result["frontier_review_reasons"] = _review_reasons(latest)
            raise RuntimeError("frontier_retry_changed")

        for pid in sorted(expired):
            db.execute("SAVEPOINT archive_room")
            transitioned = False
            try:
                transitioned = ledger.archive_project_tx(pid)
                if transitioned:
                    event = {"project_id": pid, "at": now, "reason": expired[pid]}
                    ledger.artifact_add_tx(ARCHIVE_KIND, json.dumps(event, separators=(",", ":")),
                                           project_id=pid)
            except Exception as error:
                if not db.in_transaction or not _room_failure(error):
                    raise
                db.execute("ROLLBACK TO archive_room")
                errors.append(f"archive {pid}: {type(error).__name__}")
                if transitioned and event_error is None:
                    event_error = error
            else:
                # Unknown and already archived rooms only lose the stale hold.
                cleared.add(pid)
                del entries[str(pid)]
                if transitioned:
                    archived.append(pid)
            db.execute("RELEASE archive_room")
        if cleared:
            saved = db.execute("UPDATE artifacts SET content=? WHERE artifact_id=?",
                               (json.dumps(entries, separators=(",", ":")), row["artifact_id"]))
            if saved.rowcount != 1:
                raise RuntimeError("frontier_retry_not_saved")

    if result is not None:
        if errors:
            result.setdefault("errors", []).extend(errors)
        if archived:
            result["frontier_auto_archived"] = archived
        # finish() reported these holds before the transaction committed.
        if result.get("frontier_review"):
            result["frontier_review"] = [pid for pid in result["frontier_review"] if pid not in cleared]
        if result.get("frontier_review_reasons"):
            result["frontier_review_reasons"] = {pid: kind for pid, kind in result["frontier_review_reasons"].items()
                                                 if pid not in cleared}
    if event_error is not None:
        # Keep the collector's failure alert even when other rooms succeeded.
        raise event_error
    return archived


def clear_listed(ledger, listed, result=None):
    """Persist returns before any later fetch can abort the tick."""
    row = _latest_retry(ledger.db)
    if row and listed:
        entries = loads_dict(row["content"]) or {}
        keys = entries.keys() & {str(pid) for pid in listed if valid_id(pid)}
        if keys:
            for key in keys:
                del entries[key]
            value = json.dumps(entries, separators=(",", ":"))
            with ledger.db:
                ledger.db.execute("UPDATE artifacts SET content=? WHERE artifact_id=?", (value, row["artifact_id"]))
            row = dict(row, content=value)
            if result is not None:
                result["frontier_review"] = _review(_previous(row, set()))
    return row


def for_snapshot(ledger, snapshot, *, enabled=True, result=None):
    """A usable listing clears returning rooms' holds even when paired retries are disabled."""
    if not isinstance(snapshot, UnreadSnapshot):
        return None
    returned = listed_rooms(snapshot)
    row = clear_listed(ledger, returned)
    if enabled and returned:
        return FrontierRetry(ledger, snapshot, row)
    if row:
        # A tick without a paired walk (outage catch-up, empty listing, --no-backfill)
        # observes no room: counts stay. No finish() runs to report holds or filter archives.
        previous = _previous(row, returned)
        active = {p["project_id"] for p in ledger.frontier_patients()} if previous else set()
        kept = {pid: entry for pid, entry in previous.items() if pid in active}
        review = _review(kept)
        if review and result is not None:
            result["frontier_review"] = review
            reasons = _review_reasons(kept)
            if reasons:
                result["frontier_review_reasons"] = reasons
        value = json.dumps(kept, sort_keys=True, separators=(",", ":"))
        if row["content"] != value:
            with ledger.db:
                ledger.db.execute("UPDATE artifacts SET content=? WHERE artifact_id=?", (value, row["artifact_id"]))
    return None


def _gone(error):
    status = getattr(error, "status", None)
    return type(status) is int and (getattr(error, "kind", None), status) in GONE


class FrontierRetry:
    """One tick's observations. Nothing here archives a room or advances coverage."""

    def __init__(self, ledger, snapshot, row):
        self.ledger = ledger
        self.at = snapshot.timestamp
        self.listed = _listed_ids(snapshot)
        self._row = row
        self.previous = _previous(row, self.listed)
        self.due = set()
        # A tick walks only a slice of the active rooms. A cooldown outside that slice still
        # means collection is incomplete, just as a review hold stays visible across slices.
        self.waiting = {pid for pid, (count, at, _kind) in self.previous.items()
                        if STRIKES <= count < REVIEW_STRIKES and self.at - at < WAIT_S}
        self.review = {pid for pid, (count, _, _kind) in self.previous.items() if count == REVIEW_STRIKES}
        self.probes = set()
        self.history = set()
        self.read = set()
        self.walked = set()
        self.kinds = {}

    def window(self, order):
        # A session replay starts a fresh attempt, never a second strike.
        self.probes.clear()
        self.read.clear()
        self.due = {row["project_id"] for row in order} - self.review - self.waiting
        return [row for row in order if row["project_id"] in self.due]

    def probe_failed(self, pid, error):
        if pid not in self.listed and _gone(error):
            self.probes.add(pid)

    def probe_read(self, pid):
        """The room answered its latest-post probe: it is reachable."""
        self.read.add(pid)

    def begin_history(self):
        """Discard observations from an aborted session before replay."""
        self.history.clear()
        self.walked.clear()
        self.kinds.clear()

    def history_failed(self, pid, error):
        if pid in self.probes and _gone(error):
            self.history.add(pid)
            # The confirming answer's kind is the record's evidence: "forbidden" the account
            # was removed from the room, "http_error" the room itself is gone.
            self.kinds[pid] = getattr(error, "kind", None)

    def history_read(self, pid):
        """A history walk of the room returned without error: it is reachable."""
        self.walked.add(pid)

    def finish(self, result):
        # Reappearance clears the record even before this room's turn in the walk.
        # A paired GONE answer in a due window advances; a successful read clears. A room the
        # tick did not reach, or answered differently, keeps its count and its date.
        # A patient the walk no longer visits (archived) needs no record.
        active = {row["project_id"] for row in self.ledger.frontier_patients()} if self.previous else set()
        # A strike needs a later snapshot than the last one; review holds survive clock changes.
        struck = {pid for pid in self.history & self.due if self.previous.get(pid, (0, 0, None))[1] < self.at}
        cleared = ((self.read | self.walked) & self.due) - self.history
        counts = {pid: value for pid, value in self.previous.items()
                  if pid not in cleared and pid in active}
        for pid in struck:
            count = self.previous.get(pid, (0, 0, None))[0]
            counts[pid] = (min(REVIEW_STRIKES, count + 1), self.at, self.kinds.get(pid))
        waiting = self.waiting & active
        if waiting:
            result["frontier_waiting"] = len(waiting)
        # Expiry permits a retry. Only a walk of this room resolves the outstanding gap.
        pending = {pid for pid, (count, _at, _kind) in counts.items()
                   if STRIKES <= count < REVIEW_STRIKES and pid not in struck}
        if pending:
            result["incomplete"].extend(sorted(pending.difference(result["incomplete"])))
            # the rooms this tick counts as incomplete only while their recheck is pending
            result["frontier_rechecking"] = sorted(pending)
        # unread rooms a person has to check; never part of the incomplete verdict
        review = _review(counts)
        if review:
            result["frontier_review"] = review
            reasons = _review_reasons(counts)
            if reasons:
                result["frontier_review_reasons"] = reasons
        if not counts and not self._row:
            return
        value = json.dumps(counts, sort_keys=True, separators=(",", ":"))
        if not self._row:
            self.ledger.artifact_add(KIND, value)
        elif self._row["content"] != value:
            with self.ledger.db:
                self.ledger.db.execute("UPDATE artifacts SET content=?, created_at=? WHERE artifact_id=?",
                                       (value, self.at, self._row["artifact_id"]))
