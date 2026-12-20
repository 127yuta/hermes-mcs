"""Bound repeat reads only for unlisted rooms with paired, first-page 404s.

A room still missing after REVIEW_STRIKES paired observations is set aside for a
person to check: the paired walk no longer reads it or counts it as unfinished. It
is reported as unread under ``frontier_review`` until it is listed again or its
patient is archived. Nothing here archives a room or deletes its posts."""
import json

from mcs_contract import UnreadSnapshot, valid_id
from mcs_util import loads_dict

KIND = "frontier_missing_retry_v1"
STRIKES = 3
WAIT_S = 2 * 3600
FORGET_S = 12 * 3600
# STRIKES consecutive ticks, then one recheck every WAIT_S: about a day of 404s.
REVIEW_STRIKES = STRIKES + 12


def _listed_ids(snapshot):
    return {p.project_id for group in (snapshot.listed_patients, snapshot.patients) for p in group}


def listed_rooms(snapshot):
    """Only a complete listing is positive evidence of a room's return."""
    if (isinstance(snapshot, UnreadSnapshot) and valid_id(snapshot.timestamp) and snapshot.listed_patients
            and all(valid_id(p.project_id) for p in snapshot.listed_patients)):
        return _listed_ids(snapshot)
    return set()


def _previous(row, listed, now=None):
    previous = {}
    stored = loads_dict(row["content"]) if row else None
    for pid, entry in (stored or {}).items():
        if not (pid.isascii() and pid.isdecimal() and len(pid) <= 19
                and valid_id(int(pid)) and str(int(pid)) == pid
                and isinstance(entry, list) and len(entry) == 2):
            continue
        count, at = entry
        # Review holds survive clock changes. Streaks need a paired walk and a later timestamp.
        if (type(count) is int and 1 <= count <= REVIEW_STRIKES and valid_id(at)
                and (count == REVIEW_STRIKES or now is not None and 0 < now - at < FORGET_S)
                and int(pid) not in listed):
            previous[int(pid)] = (count, at)
    return previous


def clear_listed(ledger, listed, result=None):
    """Persist returns before any later fetch can abort the tick."""
    row = ledger.db.execute(
        "SELECT artifact_id,content FROM artifacts WHERE kind=? ORDER BY artifact_id DESC LIMIT 1",
        (KIND,)).fetchone()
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
                result["frontier_review"] = sorted(_previous(row, set()))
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
        # An outage catch-up resets streaks but may be the only tick to see the room again.
        # No paired walk means no finish() to report outstanding holds or filter archives.
        previous = _previous(row, returned)
        active = {p["project_id"] for p in ledger.frontier_patients()} if previous else set()
        kept = {pid: entry for pid, entry in previous.items() if pid in active}
        if kept and result is not None:
            result["frontier_review"] = sorted(kept)
        value = json.dumps(kept, sort_keys=True, separators=(",", ":"))
        if row["content"] != value:
            with ledger.db:
                ledger.db.execute("UPDATE artifacts SET content=? WHERE artifact_id=?", (value, row["artifact_id"]))
    return None


def _not_found(error):
    return (getattr(error, "kind", None) == "http_error"
            and type(error.status) is int and error.status == 404)


class FrontierRetry:
    """One tick's observations. Nothing here archives a room or advances coverage."""

    def __init__(self, ledger, snapshot, row):
        self.ledger = ledger
        self.at = snapshot.timestamp
        self.listed = _listed_ids(snapshot)
        self._row = row
        self.previous = _previous(row, self.listed, self.at)
        self.due = set()
        # A tick walks only a slice of the active rooms. A cooldown outside that slice still
        # means collection is incomplete, just as a review hold stays visible across slices.
        self.waiting = {pid for pid, (count, at) in self.previous.items()
                        if STRIKES <= count < REVIEW_STRIKES and self.at - at < WAIT_S}
        self.review = {pid for pid, (count, _) in self.previous.items() if count == REVIEW_STRIKES}
        self.probes = set()
        self.history = set()

    def window(self, order):
        # A session replay starts a fresh attempt, never a second strike.
        self.probes.clear()
        self.due = {row["project_id"] for row in order} - self.review - self.waiting
        return [row for row in order if row["project_id"] in self.due]

    def probe_failed(self, pid, error):
        if pid not in self.listed and _not_found(error):
            self.probes.add(pid)

    def begin_history(self):
        """Discard observations from an aborted session before replay."""
        self.history.clear()

    def history_failed(self, pid, error):
        if pid in self.probes and _not_found(error):
            self.history.add(pid)

    def finish(self, result):
        # Reappearance clears the record even before this room's turn in the walk.
        # Any different, partial or missing observation in a due window starts over.
        # A patient the walk no longer visits (archived) needs no record.
        active = {row["project_id"] for row in self.ledger.frontier_patients()}
        counts = {pid: value for pid, value in self.previous.items()
                  if pid not in self.due and pid in active}
        for pid in self.history & self.due:
            count = self.previous.get(pid, (0, 0))[0]
            counts[pid] = (min(REVIEW_STRIKES, count + 1), self.at)
        waiting = self.waiting & active
        if waiting:
            result["frontier_waiting"] = len(waiting)
        # Expiry permits a retry. Only a walk of this room resolves the outstanding gap.
        pending = {pid for pid, (count, _) in counts.items()
                   if STRIKES <= count < REVIEW_STRIKES and pid not in self.due}
        if pending:
            result["incomplete"].extend(sorted(pending.difference(result["incomplete"])))
        # unread rooms a person has to check; never part of the incomplete verdict
        review = sorted(pid for pid, (count, _) in counts.items() if count == REVIEW_STRIKES)
        if review:
            result["frontier_review"] = review
        if not counts and not self._row:
            return
        value = json.dumps(counts, sort_keys=True, separators=(",", ":"))
        if not self._row:
            self.ledger.artifact_add(KIND, value)
        elif self._row["content"] != value:
            with self.ledger.db:
                self.ledger.db.execute("UPDATE artifacts SET content=?, created_at=? WHERE artifact_id=?",
                                       (value, self.at, self._row["artifact_id"]))
