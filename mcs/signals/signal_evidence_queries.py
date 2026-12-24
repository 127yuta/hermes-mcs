"""Read current patient and responder evidence for signal detection without owning transactions."""
from __future__ import annotations

from itertools import islice
import json
import re
import sqlite3

import clinical_scope
from clinical_values import patient_item_scope
from extraction_predicates import (
    FACT_KINDS_SQL, current_extract_pred, current_fact_pred, json_or_null,
)
from medication_queries import (
    CHANGE_ACTIONS, ITEM_CONFIRMED_SQL, JSON_OBJECT_SQL,
    iter_period_ends, med_capability_evidence, med_is_patient_current,
    med_period_artifacts, transition_cooccurrences,
)
from mcs_queries import DAY_S


# FROM fragment of the reads bounded by posting time: messages before their
# artifacts, so only extractions of posts inside the window are read. CROSS JOIN
# fixes that order, because an open upper bound can make the planner walk every
# stored extraction first. How the messages themselves are found (the time index
# or a scan of a message index) stays the planner's choice.
FACTS_BY_MESSAGE_SQL = ("FROM messages m JOIN patients p ON p.project_id=m.project_id "
                        "CROSS JOIN artifacts a ON a.message_id=m.message_id")


# A poster's own plan needs no reply. A question addressed to the
# pharmacy is still a consultation, so it stays eligible.
REQ_ACTIONABLE_SQL = (f"COALESCE(json_extract({JSON_OBJECT_SQL},'$.kind'),'') "
                      "<> 'self_plan'")


def _pid_filter(project_ids, col="m.project_id"):
    """SQL AND-predicate and bindings scoping a query to ``project_ids``."""
    if project_ids is None:
        return "", ()
    marks = ",".join("?" for _ in project_ids)
    return f" AND {col} IN ({marks})", tuple(project_ids)


def _request_rows(db, since, *, fields, where, params, until=None, project_ids=None):
    """Stream current, confirmed requests in message order from a single statement.

    Requests of one message follow the artifact id, then their stored position:
    the order reaches the signal evidence, so it is never left to the planner.
    Fields and where are internal SQL fragments. Bind target and author values
    through params. Only unanswered-request detectors have an upper time bound.
    """
    cutoff = "" if until is None else "AND m.posted_at_ts <= ?"
    window = (since,) if until is None else (since, until)
    pid_sql, pid_params = _pid_filter(project_ids, "m.project_id")
    return db.execute(
        f"""SELECT m.project_id, m.message_id, m.posted_at_ts, {fields}
            {FACTS_BY_MESSAGE_SQL}
            CROSS JOIN json_each({json_or_null('a.content')},'$.requests') je
            WHERE a.kind IN ({FACT_KINDS_SQL})
              {current_fact_pred()}
              {pid_sql}
              AND m.posted_at_ts IS NOT NULL
              AND m.posted_at_ts >= ?
              {cutoff}
              AND COALESCE(p.is_archived,0)=0
              AND {ITEM_CONFIRMED_SQL}
              AND {REQ_ACTIONABLE_SQL}
              AND ({where})
            ORDER BY m.project_id, m.message_id, a.artifact_id, je.key""",
        (*pid_params, *window, *params))


def _patient_fact_keys(db, key, horizon, project_ids=None):
    """Source-bound item identities for SQL detectors, before latest-episode grouping."""
    pid_sql, pid_params = _pid_filter(project_ids, "m.project_id")
    valid = []
    for aid, index, raw, body, name in db.execute(
            f"SELECT a.artifact_id,je.key,je.value,m.body_text,p.patient_name "
            f"{FACTS_BY_MESSAGE_SQL} "
            f"CROSS JOIN json_each({json_or_null('a.content')},?) je "
            f"WHERE a.kind IN ({FACT_KINDS_SQL}) {current_fact_pred()} "
            f"{pid_sql} "
            "AND m.posted_at_ts>=? AND je.type='object'",
            ("$." + key, *pid_params, horizon)):
        item = json.loads(raw)
        if patient_item_scope(item, body, patient_name=name, surface=item.get("name")) == "patient":
            valid.append(f"{aid}:{index}")
    return json.dumps(valid)


def _patient_med_source(reads, horizon):
    """FROM/WHERE and bindings for named medication items tied to the patient's text."""
    pid_sql, pid_params = _pid_filter(reads.project_ids, "m.project_id")
    return (f"""{FACTS_BY_MESSAGE_SQL}
            CROSS JOIN json_each({json_or_null('a.content')},'$.meds') je
            WHERE a.kind IN ({FACT_KINDS_SQL})
              {current_fact_pred()}
              {pid_sql}
              AND (a.artifact_id || ':' || je.key) IN (SELECT value FROM json_each(?))
              AND m.posted_at_ts IS NOT NULL
              AND m.posted_at_ts >= ?
              AND COALESCE(p.is_archived,0)=0
              AND json_type({JSON_OBJECT_SQL},'$.name')='text'
              AND TRIM(json_extract({JSON_OBJECT_SQL},'$.name'))!=''""",
            (*pid_params, reads.med_keys(horizon), horizon))


def _member_sql(col):
    """instr() test for one ? value being an element of a ", "-joined
    multi-value column (profession/organization)."""
    return f"instr(', '||COALESCE({col},'')||', ', ', '||?||', ')"



def _self_author_pred(organizations, alias="m"):
    """SQL fragment + params excluding mentions authored by configured
    own organizations — self-authored records aren't review candidates
    FOR us. Empty config -> no exclusion."""
    if not organizations:
        return "", []
    # organization holds stations joined with ", " (mcs_adapter);
    # match each listed station, not the whole joined string.
    return ("".join(f" AND {_member_sql(f'{alias}.organization')}=0"
                    for _ in organizations), list(organizations))



def _self_post_pred(professions, organizations, alias=""):
    pred, params = [], []
    for col, vals in (("profession", professions),
                      ("organization", organizations)):
        for v in vals or ():
            column = f"{alias}.{col}" if alias else col
            pred.append(f"{_member_sql(column)}>0")
            params.append(v)
    return " OR ".join(pred), params



def _self_post_exists(db, pid, ts, professions, organizations):
    """A post authored by a responder identity (pharmacist profession
    or a configured own-org) exists in the room after ts — visible
    engagement on the record. No identity configured -> never counts."""
    pred, params = _self_post_pred(professions, organizations)
    if not pred:
        return False
    return db.execute(
        f"SELECT 1 FROM messages WHERE project_id=? AND posted_at_ts>?"
        " AND body_state IS NOT 'deleted'"
        f" AND ({pred}) LIMIT 1",
        (pid, ts, *params)).fetchone() is not None



def request_registered(db, mid):
    """A registered request on the mention message is visible
    engagement — someone already turned it into a tracked item."""
    return db.execute(
        "SELECT 1 FROM requests WHERE source_message_id=? LIMIT 1",
        (mid,)).fetchone() is not None



def _engagement_checker(db, candidates, professions, organizations):
    """Read response witnesses in bounded batches at the original check point."""
    candidates = iter(candidates)
    pred, params = _self_post_pred(professions, organizations, "reply")
    response = (" OR EXISTS (SELECT 1 FROM messages reply "
                "WHERE reply.project_id=json_extract(c.value,'$[0]') "
                "AND reply.posted_at_ts>json_extract(c.value,'$[2]') "
                "AND reply.body_state IS NOT 'deleted' "
                f"AND ({pred}))") if pred else ""
    batch, matched, changes = {}, None, -1

    def check(pid, mid, ts):
        nonlocal batch, matched, changes
        while mid not in batch:
            batch = {row[1]: tuple(row) for row in islice(candidates, 256)}
            changes = -1
            if not batch:
                return (request_registered(db, mid)
                        or _self_post_exists(db, pid, ts, professions, organizations))
        if changes != db.total_changes:
            try:
                matched = {row[0] for row in db.execute(
                    "SELECT json_extract(c.value,'$[1]') FROM json_each(?) c "
                    "WHERE EXISTS (SELECT 1 FROM requests r "
                    "WHERE r.source_message_id=json_extract(c.value,'$[1]'))"
                    + response,
                    (json.dumps(list(batch.values())), *params))}
            except (sqlite3.Error, TypeError, ValueError, OverflowError):
                # Preserve per-source failure order if a bulk read is unavailable.
                matched = None
            changes = db.total_changes
        if matched is None:
            return (request_registered(db, mid)
                    or _self_post_exists(db, pid, ts, professions, organizations))
        return mid in matched

    return check



SELF_RESPONSE_REACTIONS = ("accepted", "completed")



def _self_reaction_response(db, mid):
    """The logged-in user's 承知/完了 stamp observed on the request post
    itself (capture only). Other stamps, other people's stamps and
    unfetched or invalid metadata never count."""
    from message_observations import get_message_metadata, get_metadata_shadow_status
    meta = get_message_metadata(db, mid)
    shadow = get_metadata_shadow_status(db, mid)
    if meta["last_error"] or (shadow["last_error"] and (
            shadow["checked_at"] or 0) >= (meta["checked_at"] or 0)):
        return False
    reactions = meta["reactions"] or ()
    return any(r["self_reacted"] and r["type"] in SELF_RESPONSE_REACTIONS
               for r in reactions)



def _archived_pids(db):
    """Archived rooms — med_period_artifacts (shared with mcs_stats) does
    not join patients, so the rx_period detectors exclude them here."""
    return {r[0] for r in db.execute(
        "SELECT project_id FROM patients WHERE COALESCE(is_archived,0)=1")}



def _patient_source(db, pid, mid):
    """(body_text, patient_name) of one message for scope checks, else None."""
    return db.execute("SELECT m.body_text,p.patient_name FROM messages m "
                      "JOIN patients p ON p.project_id=m.project_id "
                      "WHERE m.project_id=? AND m.message_id=?", (pid, mid)).fetchone()



def _patient_period(db, pid, mid, period):
    source = _patient_source(db, pid, mid)
    return source is not None and patient_item_scope(
        period, source[0], patient_name=source[1], surface=period.get("raw")) == "patient"



def _patient_transition(db, pid, mid):
    source = _patient_source(db, pid, mid)
    if source is None:
        return False
    matches = list(re.finditer(r"退院|転院|退所", source[0] or ""))
    return any(clinical_scope.patient_source_scope(source[0], m.start(), m.end(), patient_name=source[1]) == "patient"
               for m in matches) if matches else patient_item_scope({}, source[0], patient_name=source[1]) == "patient"



def _patient_change_message(db, pid, mid):
    for raw, body, name in db.execute(
            f"SELECT je.value,m.body_text,p.patient_name FROM artifacts a "
            "JOIN messages m ON m.message_id=a.message_id "
            "JOIN patients p ON p.project_id=m.project_id "
            f"JOIN json_each({json_or_null('a.content')},'$.meds') je "
            f"WHERE a.kind IN ({FACT_KINDS_SQL}) {current_fact_pred()} "
            "AND m.project_id=? AND m.message_id=? AND je.type='object'", (pid, mid)):
        item = json.loads(raw)
        # every condition on the SAME item, matching the SQL co-occurrence gate
        if (item.get("action") in CHANGE_ACTIONS and med_is_patient_current(item)
                and not med_capability_evidence(item.get("evidence"))
                and patient_item_scope(item, body, patient_name=name, surface=item.get("name")) == "patient"):
            return True
    return False



def _scoped_period_artifacts(db, project_ids):
    """Current extract_v1 med_periods artifacts scoped to ``project_ids``."""
    marks = ",".join("?" for _ in project_ids)
    return db.execute(
        "SELECT m.project_id, m.message_id, a.content "
        "FROM messages m CROSS JOIN artifacts a ON a.message_id=m.message_id "
        f"WHERE m.project_id IN ({marks}) AND a.kind='extract_v1'"
        f"{current_extract_pred(error_check=False)} "
        f"AND json_array_length({json_or_null('a.content')},"
        "'$.med_periods')>0",
        tuple(project_ids))


def _patient_period_ends(db, project_ids=None):
    """(pid, mid, period, end date) of the patient's own period expressions in
    unarchived rooms, in the order med_period_artifacts returns them."""
    archived = _archived_pids(db)
    if project_ids is not None:
        active = tuple(pid for pid in project_ids if pid not in archived)
        if not active:
            return
        rows = _scoped_period_artifacts(db, active)
    else:
        rows = med_period_artifacts(db)
    for pid, mid, content in rows:
        if pid in archived:
            continue
        for p, end_d in iter_period_ends(content):
            if _patient_period(db, pid, mid, p):
                yield pid, mid, p, end_d



class SharedReads:
    """Reads that several detectors repeat, kept for one evaluation.

    A kept result is dropped once this connection has written or another one has
    committed. A rollback on this connection is not detected, so callers must not
    share reads across one; the detectors never write. Callers must not modify
    the results."""

    def __init__(self, db, now, th, *, project_ids=None):
        self._db = db
        self.project_ids = (tuple(sorted(set(project_ids)))
                            if project_ids is not None else None)
        # the widest medication window: each detector still applies its own
        self._med_horizon = now - max(th["followup_max_age_d"], th["fyi_max_age_d"]) * DAY_S
        self._transition_window = (now - th["transition_lookback_d"] * DAY_S, now)
        self._transition_win_s = th["transition_med_window_d"] * DAY_S
        self._version, self._kept = None, {}

    def _once(self, key, read, *args):
        version = (self._db.total_changes,
                   self._db.execute("PRAGMA data_version").fetchone()[0])
        if version != self._version:
            self._version, self._kept = version, {}
        if key not in self._kept:
            self._kept[key] = read(self._db, *args)
        return self._kept[key]

    def med_keys(self, horizon):
        """Patient-bound medication items since ``horizon`` or earlier: the widest
        detector window. When a row there cannot be read, the caller's own window
        is read instead, so an older row fails only the detector that covers it."""
        try:
            if self.project_ids is None:
                return self._once("med_keys", _patient_fact_keys, "meds", self._med_horizon)
            return self._once("med_keys", _patient_fact_keys, "meds", self._med_horizon,
                              self.project_ids)
        except Exception:
            if horizon <= self._med_horizon:
                raise
            if self.project_ids is None:
                return _patient_fact_keys(self._db, "meds", horizon)
            return _patient_fact_keys(self._db, "meds", horizon, self.project_ids)

    def period_ends(self):
        """Every _patient_period_ends row, in its order."""
        if self.project_ids is None:
            return self._once("period_ends", lambda db: list(_patient_period_ends(db)))
        return self._once("period_ends",
                          lambda db: list(_patient_period_ends(db, self.project_ids)))

    def transitions(self):
        """transition_cooccurrences of unarchived rooms in the lookback, by any author."""
        pid_sql, pid_params = _pid_filter(self.project_ids, "d.project_id")
        return self._once("transitions", lambda db: transition_cooccurrences(
            db, win_s=self._transition_win_s,
            extra_where=f"{pid_sql} AND d.posted_at_ts >= ? AND d.posted_at_ts <= ?",
            params=(*pid_params, *self._transition_window), exclude_archived=True))

    def patient_transition(self, pid, mid):
        return self._once(("transition", pid, mid), _patient_transition, pid, mid)

    def patient_change_message(self, pid, mid):
        return self._once(("change", pid, mid), _patient_change_message, pid, mid)
