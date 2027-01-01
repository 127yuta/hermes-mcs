"""Prospective review-candidate signals — MCS-STAT-PROSPECTIVE T2.

Runs inside the main check pipeline (stage_derive) against the live
ledger. Candidates persist as append-only signal_v1 artifacts — one row
per lifecycle transition, keyed by meta.key; the current state of a
signal is its LATEST row (same pattern as semantic generations and
loop_candidate/loop_event). Notifications reach notify_outbox only when
config `signals.notify` is true — never by default, and queued intents
are suppressed at send time if the flag has since been turned off.

Honesty rules carried from the spec:
- A signal says "review may be warranted" — never that care was missed.
  Absence of a follow-up record is reported as exactly that.
- Thresholds are fixed constants unless a human approves an override
  via the ops.signal_policy command (signal_policy_v1 artifacts,
  latest wins, receipted). Viewing statistics never feeds back into
  detection (no adaptive tuning).
- evidence = stable identities (message/request ids, raw surface forms);
  context = volatile counters measured at detection time. note is
  frozen at detection so it can never disagree with its own row.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from datetime import datetime

import fetch_job_kinds
from mcs_queries import DAY_S, JST

from mcs_util import loads_dict
from self_identity import self_sets
import signal_list_stats
from signal_evidence_queries import (
    SharedReads,
    _self_post_exists,
    request_registered,
    _self_reaction_response,
)

from signal_policy import (
    approved_policy,
    resolve_policy,
    resolved_policy,
)
from signal_detectors import (
    _request_overdue, _request_aging, _med_followup,
    _rx_request_visibility, _adherence_concern,
    _discharge_notice, _inquiry_replied, _symptom_after_med, _comm_concentration,
    _rx_period_expiry, _rx_period_lapsed, _transition_reconciliation, _posting_silence,
    unanswered_request_detector, unanswered_inquiry_detector,
    concentration_threshold, _profession_expansion)
from unanswered_configuration import modules_from_config as _unanswered_modules_from_config
from unanswered_contract import by_signal_type as _unanswered_by_type
from signal_notices import _notify_opened
from signal_store import (ARTIFACT_KIND, _insert, _signal_tier,
                          iter_latest_signal_states, latest_signal_states,
                          signal_message_ids)

FEEDBACK_KIND = "signal_feedback_v1"
EVAL_KIND = "signal_eval_v1"
FEEDBACK_OBSERVATION_LIMIT = 4096

_PATIENT_ARTIFACT_KINDS = (
    "semantic_facts_v4",
    "canonical_projection",
    "extract_llm",
    "extract_v1",
)
_GLOBAL_ARTIFACT_KINDS = (
    "self_profile_v1",
    "station_staff_v1",
    "signal_policy_v1",
)


# Unanswered detection is declaration-driven since #1974: the bundled occupations'
# lightweight declarations resolve through the same configuration path the host uses,
# and detection, re-evaluation and display all read the one declaration. Production
# composes the pharmacy declaration only; additional occupations connect their own
# declarations in composition and are never wired into this static registry silently.
_UNANSWERED_MODULES = _unanswered_modules_from_config(None)
UNANSWERED_BY_TYPE = _unanswered_by_type(_UNANSWERED_MODULES)
_UNANSWERED_PHARMACY = next(m for m in _UNANSWERED_MODULES if m.owner == "pharmacy")
# The two historical detector entry points keep their names and their exact positions
# in DETECTORS; they are the pharmacy declaration passed through the generic builder.
_pharmacist_request = unanswered_request_detector(_UNANSWERED_PHARMACY.request)
_pharmacist_inquiry = unanswered_inquiry_detector(_UNANSWERED_PHARMACY.inquiry)

DETECTORS = (("request_overdue", _request_overdue),
             ("request_aging", _request_aging),
             ("med_change_no_followup", _med_followup),
             ("pharmacist_request_unanswered", _pharmacist_request),
             ("rx_request_visibility", _rx_request_visibility),
             ("pharmacist_inquiry_unanswered", _pharmacist_inquiry),
             ("adherence_concern", _adherence_concern),
             ("discharge_notice", _discharge_notice),
             ("symptom_after_med_change", _symptom_after_med),
             ("comm_concentration", _comm_concentration),
             ("posting_silence", _posting_silence),
             ("rx_period_expiry", _rx_period_expiry),
             ("rx_period_lapsed", _rx_period_lapsed),
             ("transition_reconciliation", _transition_reconciliation))

# Every detector bounds its candidates by a window ending at ``now`` (and
# _resolution ages evidence out against ``now``), so a result can change with
# the clock alone. Scheduled evaluation therefore re-runs each detector at
# least this often even when its inputs are unchanged, and after a JST date
# change.
SCHEDULED_INTERVAL_S = 1800


def _request_causes(db, stype, pid, ev, now, th):
    """Exclusions observed on the stored request row of a request signal."""
    causes = []
    row = db.execute(
        "SELECT status,due_date,created_at FROM requests "
        "WHERE request_id=? AND project_id=?",
        (ev.get("request_id"), pid)).fetchone()
    if row is None:
        causes.append("request_missing")
    elif row["status"] not in ("open", "in_progress"):
        causes.append("request_status_changed")
    elif stype == "request_overdue" and row["due_date"] != ev.get("due_date"):
        causes.append("request_due_changed")
    elif stype == "request_aging" and row["created_at"] > now - th["req_age_days"] * DAY_S:
        causes.append("request_age_changed")
    return causes


def _message_causes(db, stype, pid, old, now, th, sig_cfg):
    """Exclusions of a message-evidenced signal: room, evidence, age, responses, condition."""
    causes = []
    ev = old["evidence"]
    patient = db.execute(
        "SELECT is_archived FROM patients WHERE project_id=?", (pid,)).fetchone()
    if patient is None:
        causes.append("project_missing")
    elif patient[0]:
        causes.append("project_archived")
    mids = signal_message_ids(old)
    # Med episodes may have truncated evidence; do not claim all their
    # mentions aged out or were answered from a partial evidence list.
    complete = ev.get("mention_count", len(mids)) == len(mids)
    messages = [db.execute(
        "SELECT posted_at_ts,body_state FROM messages "
        "WHERE message_id=? AND project_id=?", (mid, pid)).fetchone()
        for mid in mids]
    if mids and any(m is None for m in messages):
        causes.append("evidence_missing")
    elif mids and all(m["body_state"] == "deleted" for m in messages):
        causes.append("evidence_deleted")
    horizon = {
        "med_change_no_followup": th["followup_max_age_d"],
        "rx_request_visibility": th["fyi_max_age_d"],
        "adherence_concern": th["fyi_max_age_d"],
        "symptom_after_med_change": th["fyi_max_age_d"],
        "discharge_notice": th["transition_lookback_d"],
        "transition_reconciliation": th["transition_lookback_d"],
    }.get(stype)
    if horizon is None and stype in UNANSWERED_BY_TYPE:
        # every declared unanswered detection ages its evidence out on the FYI horizon
        horizon = th["fyi_max_age_d"]
    anchors = messages
    if stype == "transition_reconciliation":
        anchor = db.execute(
            "SELECT posted_at_ts,body_state FROM messages WHERE message_id=?",
            (ev.get("discharge_message_id"),)).fetchone()
        anchors = [anchor]
    if (horizon is not None and anchors and complete
            and all(m is not None and m["posted_at_ts"] is not None
                    and m["posted_at_ts"] < now - horizon * DAY_S
                    for m in anchors)):
        causes.append("evidence_aged_out")
    causes.extend(_response_causes(db, stype, pid, mids, messages, complete, th, sig_cfg))
    if stype in ("rx_period_expiry", "rx_period_lapsed"):
        end = datetime.strptime(ev["end"], "%Y-%m-%d").date()
        age = (datetime.fromtimestamp(now, JST).date() - end).days
        if age > (0 if stype == "rx_period_expiry" else th["rx_lapsed_days"]):
            causes.append("evidence_aged_out")
    if stype == "posting_silence" and not causes:
        last_seen = ev.get("last_posted_at")
        newest = db.execute(
            "SELECT MAX(posted_at_ts) FROM messages WHERE project_id=? "
            "AND posted_at_ts<=? AND body_state IS NOT 'deleted'",
            (pid, now)).fetchone()[0]
        if (type(last_seen) in (int, float) and type(newest) in (int, float)
                and newest > last_seen):
            causes.append("new_post_observed")
    if stype == "comm_concentration" and not causes:
        count = db.execute(
            "SELECT COUNT(*) FROM messages WHERE project_id=? "
            "AND posted_at_ts>=? AND posted_at_ts<? "
            "AND body_state IS NOT 'deleted'",
            (pid, now - th["conc_window_h"] * 3600, now)).fetchone()[0]
        threshold, _baseline, _median = concentration_threshold(db, pid, now, th)
        if count < threshold and len(_profession_expansion(db, pid, now, th)) < 2:
            causes.append("volume_below_threshold")
    return causes


def _response_causes(db, stype, pid, mids, messages, complete, th, sig_cfg):
    """Responses observed after a single-message or medication-episode signal."""
    causes = []
    unanswered = UNANSWERED_BY_TYPE.get(stype)
    unanswered_kind = unanswered[2] if unanswered is not None else None
    engagement_types = (
        "rx_request_visibility",
        "adherence_concern", "symptom_after_med_change", "discharge_notice")
    if (stype in engagement_types or unanswered_kind == "request") and len(mids) == 1:
        mid, message = mids[0], messages[0]
        if request_registered(db, mid):
            causes.append("request_registered")
        orgs, profs, _ = self_sets(sig_cfg, db)
        if (message is not None and message["posted_at_ts"] is not None
                and _self_post_exists(db, pid, message["posted_at_ts"], profs, orgs)):
            causes.append("responder_post")
        if (unanswered_kind == "request"
                and isinstance(sig_cfg, dict)
                and sig_cfg.get("self_reaction_response") is True
                and _self_reaction_response(db, mid)):
            causes.append("self_reaction_observed")
    elif unanswered_kind == "inquiry" and len(mids) == 1:
        orgs, _, _ = self_sets(sig_cfg, db)
        message = messages[0]
        if (message is not None and message["posted_at_ts"] is not None
                and _inquiry_replied(db, pid, mids[0], message["posted_at_ts"], orgs,
                                     addressee=unanswered[1].addressee)):
            causes.append("reply_observed")
    elif stype == "med_change_no_followup" and mids and complete:
        if all(request_registered(db, mid) for mid in mids):
            causes.append("request_registered")
        if all(m is not None and m["posted_at_ts"] is not None
               and db.execute(
                   "SELECT 1 FROM messages WHERE project_id=? "
                   "AND posted_at_ts>? AND posted_at_ts<=? "
                   "AND body_state IS NOT 'deleted' LIMIT 1",
                   (pid, m["posted_at_ts"],
                    m["posted_at_ts"] + th["followup_days"] * DAY_S)).fetchone()
               for m in messages):
            causes.append("followup_record")
    return causes


def _resolution(db, old, now, th, sig_cfg):
    """Observe exclusion gates AFTER the detector has decided to resolve.

    The cause describes a sufficient exclusion of the stored evidence, not
    clinical completion. Unexplained absence stays unclassified, rather than
    being labelled care completed or condition cleared. Multiple simultaneous
    exclusions are not assigned a counterfactual causal priority.
    """
    stype, pid = old["type"], old["project_id"]
    ev = old["evidence"]
    try:
        if stype in ("request_overdue", "request_aging"):
            causes = _request_causes(db, stype, pid, ev, now, th)
        else:
            causes = _message_causes(db, stype, pid, old, now, th, sig_cfg)
    except (sqlite3.Error, KeyError, TypeError, ValueError, OverflowError):
        # Measurement cannot veto the already-made lifecycle decision.
        return {"cause": "unclassified", "observed_causes": [],
                "reason": "measurement_unavailable", "prior_state": old["state"]}
    return {"cause": causes[0] if len(causes) == 1 else
            "multiple_exclusions" if causes else "unclassified",
            "observed_causes": causes, "prior_state": old["state"],
            "basis": "stored_evidence_exclusion"}


def _same_evidence(old, new):
    """Ignore message-id order and repeats. For independent actions or mentions
    of one post, ignore only order: a changed value or count is new evidence."""
    def identity(evidence):
        if not isinstance(evidence, dict):
            return evidence
        result = {k: sorted(set(v)) if k.endswith("message_ids") and isinstance(v, list)
                  and all(type(x) is int for x in v) else v for k, v in evidence.items()}
        mids = result.get("message_ids")
        if len(result) == 2 and isinstance(mids, list) and len(mids) == 1 and type(mids[0]) is int:
            for key in ("request_actions", "mentions"):
                values = result.get(key)
                if isinstance(values, list) and all(isinstance(x, str) and x for x in values):
                    result[key] = sorted(values)
        return result
    return identity(old) == identity(new)


def _eval_state(db):
    """(artifact_id, state) of the single in-place evaluation-progress row."""
    row = db.execute("SELECT artifact_id, content FROM artifacts WHERE kind=? "
                     "ORDER BY artifact_id DESC LIMIT 1", (EVAL_KIND,)).fetchone()
    state = loads_dict(row[1]) if row else None
    if state is None or not isinstance(state.get("ran_at"), dict):
        state = {"ran_at": {}}
    return (row[0] if row else None), state


def _detector_order(next_start, sig_cfg):
    """Immediate-tier detectors first, then the rest rotated to resume where
    the previous deadline cut off — a fixed order would starve the tail."""
    immediate = [d for d in DETECTORS if _signal_tier(sig_cfg, d[0]) == "immediate"]
    rest = [d for d in DETECTORS if d not in immediate]
    names = [name for name, _ in rest]
    start = names.index(next_start) if next_start in names else 0
    return immediate + rest[start:] + rest[:start]


def _complete_eval_at(state):
    """Oldest per-detector success time: every detector has been evaluated
    at least once since then. None until all of them have."""
    ran = state.get("ran_at") if isinstance(state, dict) else None
    times = [ran.get(name) if isinstance(ran, dict) else None for name, _ in DETECTORS]
    if all(type(t) in (int, float) and 0 <= t < 1e12 for t in times):
        return min(times)
    return None


def complete_eval_at(db):
    """Oldest time from which every detector has completed at least once."""
    return _complete_eval_at(_eval_state(db)[1])


def _save_eval_state(db, eval_id, state, next_start, ran_types,
                     deferred_types, errors, now, input_fingerprint=None,
                     *, watermark=None, update_ran_at=True):
    """Save the per-detector run times and the inputs the detectors reflect.

    ``input_fingerprint`` names the inputs this run evaluated (None for an unscheduled
    run, which keeps the stored one). A complete run stores it. A partial run (deferred
    or failed detectors) keeps the stored one when it evaluated the same inputs and
    drops it otherwise: the detectors that did run no longer reflect the stored inputs,
    so the next scheduled run evaluates every detector.

    An incremental (patient-scoped) run passes ``update_ran_at=False`` so untouched
    patients keep their last full-evaluation timestamps and the periodic full timer
    (SCHEDULED_INTERVAL_S / JST date change) still fires on schedule."""
    names = {name for name, _ in DETECTORS}
    ran_at = {name: t for name, t in state["ran_at"].items() if name in names}
    if update_ran_at:
        ran_at.update((name, now) for name in ran_types)
    previous = state.get("input_fingerprint")
    prev_wm = state.get("watermark")
    if input_fingerprint is None:
        fingerprint = previous
        stored_wm = prev_wm
    elif deferred_types or errors:
        keep = update_ran_at and input_fingerprint == previous
        fingerprint = previous if keep else None
        stored_wm = prev_wm if keep else None
    else:
        fingerprint = input_fingerprint
        stored_wm = watermark
    content = {"v": 1, "at": now, "ran_at": ran_at,
               "next_start": next_start,
               "deferred": deferred_types, "errors": errors}
    if fingerprint is not None:
        content["input_fingerprint"] = fingerprint
    if stored_wm is not None:
        content["watermark"] = stored_wm
    content = json.dumps(content)
    if eval_id is None:
        db.execute("INSERT INTO artifacts(kind,content,meta,created_at) "
                   "VALUES(?,?,?,?)", (EVAL_KIND, content, "{}", now))
    else:
        db.execute("UPDATE artifacts SET content=? WHERE artifact_id=?",
                   (content, eval_id))


def _scheduled_input_fingerprint(settings_digest, data_fingerprint, thresholds):
    raw = json.dumps({"data": data_fingerprint,
                      "settings": settings_digest,
                      "thresholds": thresholds},
                     sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def _parse_derive_fingerprint(data_fingerprint):
    """Extract reusable counts/max-ids from a derive_inputs.fingerprint() v1 JSON string."""
    if not isinstance(data_fingerprint, str):
        return None
    try:
        doc = json.loads(data_fingerprint)
    except (ValueError, TypeError, RecursionError):
        return None
    if not isinstance(doc, dict) or doc.get("v") != 1:
        return None
    arts = doc.get("artifacts")
    msgs = doc.get("messages")
    rev = doc.get("message_revisions")
    reqs = doc.get("requests")
    epochs = doc.get("epochs")
    if not (isinstance(arts, list) and _valid_pair(msgs)
            and type(rev) is int and rev >= 0
            and isinstance(reqs, list) and len(reqs) == 4
            and isinstance(epochs, list)):
        return None
    p_kinds = set(_PATIENT_ARTIFACT_KINDS)
    g_kinds = set(_GLOBAL_ARTIFACT_KINDS)
    fact_count = 0
    fact_max_id = 0
    global_arts = []
    for row in arts:
        if not (isinstance(row, list) and len(row) == 3
                and isinstance(row[0], str)
                and type(row[1]) is int and type(row[2]) is int):
            return None
        if row[0] in p_kinds:
            fact_count += row[1]
            if row[2] > fact_max_id:
                fact_max_id = row[2]
        elif row[0] in g_kinds:
            global_arts.append([row[0], row[1], row[2]])
    global_arts.sort(key=lambda r: r[0])
    return {
        "msg": msgs,
        "rev_max_rowid": rev,
        "fact": [fact_count, fact_max_id],
        "global_arts": global_arts,
        "requests": reqs,
        "epochs": epochs,
    }


def _read_epochs(db) -> list:
    """Read [source_epoch, analysis_epoch, source_invalid, analysis_invalid] from semantic_sched."""
    epochs = [0, 0, False, False]
    row = db.execute(
        "SELECT payload FROM fetch_jobs WHERE kind='semantic_sched' "
        "AND project_id=0 AND message_id=0").fetchone()
    if row is not None:
        payload = loads_dict(row[0])
        if isinstance(payload, dict):
            epochs = [
                payload.get("source_epoch") if type(payload.get("source_epoch")) is int else 0,
                payload.get("analysis_epoch") if type(payload.get("analysis_epoch")) is int else 0,
                payload.get("source_epoch_invalid") is True,
                payload.get("analysis_epoch_invalid") is True,
            ]
    return epochs


def _valid_epochs(value) -> bool:
    return (isinstance(value, list) and len(value) == 4
            and type(value[0]) is int and type(value[1]) is int
            and type(value[2]) is bool and type(value[3]) is bool
            and value[0] >= 0 and value[1] >= 0)


def _capture_watermark(db, settings_digest, th, data_fingerprint=None) -> dict:
    """Capture conservative input watermarks for patient-scoped incremental evaluation."""
    parsed = _parse_derive_fingerprint(data_fingerprint)
    if parsed is not None:
        msg_pair = parsed["msg"]
        rev_count = db.execute("SELECT COUNT(*) FROM message_revisions").fetchone()[0]
        rev_pair = [rev_count, parsed["rev_max_rowid"]]
        fact_pair = parsed["fact"]
        global_arts = parsed["global_arts"]
        requests_fp = parsed["requests"]
        epochs = parsed["epochs"]
    else:
        msg_count, msg_max_id = db.execute(
            "SELECT COUNT(*), COALESCE(MAX(message_id), 0) FROM messages").fetchone()
        msg_pair = [msg_count, msg_max_id]
        rev_count, rev_max_rowid = db.execute(
            "SELECT COUNT(*), COALESCE(MAX(rowid), 0) FROM message_revisions").fetchone()
        rev_pair = [rev_count, rev_max_rowid]

        p_marks = ",".join("?" * len(_PATIENT_ARTIFACT_KINDS))
        fact_count, fact_max_id = db.execute(
            f"SELECT COUNT(*), COALESCE(MAX(artifact_id), 0) FROM artifacts WHERE kind IN ({p_marks})",
            _PATIENT_ARTIFACT_KINDS).fetchone()
        fact_pair = [fact_count, fact_max_id]

        g_marks = ",".join("?" * len(_GLOBAL_ARTIFACT_KINDS))
        global_arts = [
            [r[0], r[1], r[2]] for r in db.execute(
                f"SELECT kind, COUNT(*), COALESCE(MAX(artifact_id), 0) FROM artifacts "
                f"WHERE kind IN ({g_marks}) GROUP BY kind ORDER BY kind",
                _GLOBAL_ARTIFACT_KINDS)
        ]

        req_row = db.execute(
            "SELECT COUNT(*), COALESCE(MAX(request_id), 0), COALESCE(SUM(revision), 0), "
            "COALESCE(MAX(updated_at), 0) FROM requests").fetchone()
        requests_fp = [req_row[0], req_row[1], req_row[2] or 0, req_row[3]]
        epochs = _read_epochs(db)

    p_hash = hashlib.sha256()
    patient_count = 0
    for pid, archived, fstate, hfloor, pname in db.execute(
            "SELECT project_id, COALESCE(is_archived,0), COALESCE(fetch_state,''), "
            "COALESCE(history_floor,0), COALESCE(patient_name,'') "
            "FROM patients ORDER BY project_id"):
        patient_count += 1
        p_hash.update(f"{pid}:{int(bool(archived))}:{fstate}:{hfloor}:{pname}\0".encode("utf-8"))

    job_marks = ",".join("?" * len(fetch_job_kinds.SOURCE_GAP_JOB_KINDS))
    gap_row = db.execute(
        f"SELECT COUNT(*), COALESCE(MAX(rowid), 0), COALESCE(MAX(updated_at), 0) "
        f"FROM fetch_jobs WHERE (kind IN ({job_marks}) AND state IN ('pending','failed')) "
        "OR (kind='history_head' AND state IN ('pending','failed'))",
        fetch_job_kinds.SOURCE_GAP_JOB_KINDS).fetchone()
    gap_jobs = [gap_row[0], gap_row[1], gap_row[2]]

    rollup_max_id = db.execute(
        "SELECT COALESCE(MAX(artifact_id), 0) FROM artifacts WHERE kind='patient_rollup'"
    ).fetchone()[0]
    dep_loss = list(db.execute(
        "SELECT COUNT(*), COALESCE(MAX(artifact_id), 0) FROM artifacts "
        "WHERE kind='inference_dependency_loss'"
    ).fetchone())

    return {
        "v": 1,
        "msg": msg_pair,
        "rev": rev_pair,
        "fact": fact_pair,
        "global_arts": global_arts,
        "requests": requests_fp,
        "patients": [patient_count, p_hash.hexdigest()],
        "epochs": epochs,
        "rollup_max_id": rollup_max_id,
        "dep_loss": dep_loss,
        "gap_jobs": gap_jobs,
        "settings": settings_digest,
        "thresholds": hashlib.sha256(
            json.dumps(th, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest(),
    }


def _is_epoch_producing_fact(meta_raw, content_raw) -> bool:
    """Whether a newly appended patient fact artifact can account for an analysis_epoch bump.

    Excludes error rows (e.g. extract_llm_errors._fail_tx), invalidated rows,
    and unreadable documents, which never bump analysis_epoch.
    """
    meta = loads_dict(meta_raw)
    if meta is None or meta.get("error") or meta.get("invalidated"):
        return False
    content = loads_dict(content_raw)
    if content is None or content.get("_error"):
        return False
    return True


def _valid_pair(value) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and type(value[0]) is int and type(value[1]) is int
            and value[0] >= 0 and value[1] >= 0)


def _incremental_scope(db, prev_wm, curr_wm):
    """Return sorted changed project_ids if incremental evaluation is provably safe, else None."""
    if not isinstance(prev_wm, dict) or prev_wm.get("v") != 1:
        return None
    for key in ("global_arts", "requests", "patients", "dep_loss", "gap_jobs",
                "settings", "thresholds"):
        if prev_wm.get(key) != curr_wm.get(key):
            return None
    for key in ("msg", "rev", "fact"):
        if not _valid_pair(prev_wm.get(key)) or not _valid_pair(curr_wm.get(key)):
            return None
    prev_epochs = prev_wm.get("epochs")
    curr_epochs = curr_wm.get("epochs")
    if not _valid_epochs(prev_epochs) or not _valid_epochs(curr_epochs):
        return None
    # source_epoch or any epoch-invalid flag change may have rewritten or
    # invalidated existing artifacts in place -> fall back to full evaluation.
    if (prev_epochs[0] != curr_epochs[0]
            or prev_epochs[2] != curr_epochs[2]
            or prev_epochs[3] != curr_epochs[3]
            or curr_epochs[2] or curr_epochs[3]):
        return None
    delta_ae = curr_epochs[1] - prev_epochs[1]
    if delta_ae < 0:
        return None

    changed = set()

    old_c, old_max = prev_wm["msg"]
    new_c, new_max = curr_wm["msg"]
    if new_c < old_c or new_max < old_max:
        return None
    if new_max == old_max:
        if new_c != old_c:
            return None
    else:
        rows = db.execute(
            "SELECT project_id FROM messages WHERE message_id > ?", (old_max,)).fetchall()
        if old_c + len(rows) != new_c:
            return None
        for (pid,) in rows:
            if type(pid) is not int:
                return None
            changed.add(pid)

    old_c, old_max = prev_wm["rev"]
    new_c, new_max = curr_wm["rev"]
    if new_c < old_c or new_max < old_max:
        return None
    if new_max == old_max:
        if new_c != old_c:
            return None
    else:
        rows = db.execute(
            "SELECT m.project_id FROM message_revisions r "
            "LEFT JOIN messages m ON m.message_id=r.message_id WHERE r.rowid > ?",
            (old_max,)).fetchall()
        if old_c + len(rows) != new_c:
            return None
        for (pid,) in rows:
            if type(pid) is not int:
                return None
            changed.add(pid)

    added_fact_units = set()
    old_c, old_max = prev_wm["fact"]
    new_c, new_max = curr_wm["fact"]
    if new_c < old_c or new_max < old_max:
        return None
    if new_max == old_max:
        if new_c != old_c:
            return None
    else:
        p_marks = ",".join("?" * len(_PATIENT_ARTIFACT_KINDS))
        rows = db.execute(
            f"SELECT a.artifact_id, a.kind, a.project_id, m.project_id, "
            f"a.message_id, a.meta, a.content "
            f"FROM artifacts a LEFT JOIN messages m ON m.message_id=a.message_id "
            f"WHERE a.artifact_id > ? AND a.kind IN ({p_marks})",
            (old_max, *_PATIENT_ARTIFACT_KINDS)).fetchall()
        if old_c + len(rows) != new_c:
            return None
        for aid, kind, apid, mpid, mid, meta_raw, content_raw in rows:
            if apid is None and mpid is None:
                return None
            if type(apid) is int:
                changed.add(apid)
            if type(mpid) is int:
                changed.add(mpid)
            if _is_epoch_producing_fact(meta_raw, content_raw):
                group = ("semantic" if kind in ("semantic_facts_v4", "canonical_projection")
                         else kind)
                added_fact_units.add((group, mid if mid is not None else ("art", aid)))

    # analysis_epoch is bumped by routine append-only extraction/publication
    # (1 per message extraction/publication) and patient_rollup rebuilds, as well
    # as by unsafe in-place rewrites/invalidations (e.g. intervention reconcile).
    # Accept analysis_epoch increments only when at least one new patient fact
    # artifact was appended and every increment is accounted for by newly
    # appended fact units + newly appended patient_rollups.
    if delta_ae > 0:
        if not added_fact_units:
            return None
        prev_rmax = prev_wm.get("rollup_max_id")
        curr_rmax = curr_wm.get("rollup_max_id")
        if type(prev_rmax) is not int or type(curr_rmax) is not int or prev_rmax < 0 or curr_rmax < 0:
            return None
        if curr_rmax > prev_rmax:
            added_rollups = db.execute(
                "SELECT COUNT(*) FROM artifacts WHERE artifact_id > ? AND kind='patient_rollup'",
                (prev_rmax,)).fetchone()[0]
        else:
            added_rollups = 0
        if delta_ae > len(added_fact_units) + added_rollups:
            return None

    patient_count = curr_wm["patients"][0]
    if not changed or patient_count <= 1:
        return None
    if len(changed) >= patient_count or len(changed) > max(1, patient_count // 2):
        return None
    return tuple(sorted(changed))


def _due_detectors(state, now):
    """Detectors not run within SCHEDULED_INTERVAL_S or not yet on this JST date."""
    ran = state.get("ran_at") if isinstance(state, dict) else {}
    if not isinstance(ran, dict):
        ran = {}
    today = datetime.fromtimestamp(now, JST).date()
    due = []
    for name, _detector in DETECTORS:
        last = ran.get(name)
        if (type(last) not in (int, float) or not 0 <= last <= now
                or now - last >= SCHEDULED_INTERVAL_S
                or datetime.fromtimestamp(last, JST).date() != today):
            due.append(name)
    return due


def _evaluate_scheduled(ledger, cfg: dict, now: float | None = None,
                        deadline: float | None = None,
                        input_fingerprint=None) -> dict:
    """Evaluate every detector when the inputs changed, else only due ones.

    The fingerprint covers ledger inputs, signal settings and the resolved
    thresholds. Because every detector's window ends at ``now``, an unchanged
    fingerprint does not keep a result valid: each detector still runs at the
    first scheduled tick SCHEDULED_INTERVAL_S after its last run (about 40
    minutes at most with a 10-minute tick) and after a JST date change.

    When inputs changed within SCHEDULED_INTERVAL_S on the same JST date and
    only a subset of patients received new messages/revisions/fact artifacts,
    evaluate only those patients while preserving the full-evaluation timer.
    """
    now = now if now is not None else time.time()
    if input_fingerprint is None:
        import derive_inputs
        input_fingerprint = derive_inputs.fingerprint(ledger.db)
    th, policy_warnings = resolved_policy(ledger.db)
    settings_digest = signal_list_stats.settings_digest(ledger.db, cfg)
    fingerprint = _scheduled_input_fingerprint(settings_digest, input_fingerprint, th)
    _eval_id, state = _eval_state(ledger.db)
    previous = state.get("input_fingerprint")
    input_changed = previous != fingerprint
    due = _due_detectors(state, now)
    if input_changed:
        selected = [name for name, _ in DETECTORS]
    else:
        selected = due
    if not selected:
        latest = latest_signal_states(ledger.db)
        return {"open": sum(1 for sig in latest.values()
                            if sig is not None and sig.get("state") == "open"),
                "opened": 0, "superseded": 0, "resolved": 0,
                "notify_enqueued": 0, "notify_digest_merged": 0,
                "notify_enabled": isinstance(cfg.get("signals"), dict)
                and cfg["signals"].get("notify") is True,
                "detectors_ran": [], "errors": [],
                "detectors_deferred": [],
                "detectors_skipped": sorted(name for name, _ in DETECTORS),
                "detector_s": {}, "apply_s": 0.0,
                "warnings": policy_warnings,
                "input_changed": False, "skipped": "unchanged"}
    curr_wm = _capture_watermark(ledger.db, settings_digest, th, input_fingerprint)
    scope_project_ids = (
        _incremental_scope(ledger.db, state.get("watermark"), curr_wm)
        if input_changed and not due else None
    )
    result = evaluate(ledger, cfg, now=now, deadline=deadline,
                      detector_names=selected, input_fingerprint=fingerprint,
                      _scope_project_ids=scope_project_ids, _watermark=curr_wm)
    result["input_changed"] = input_changed
    result["detectors_skipped"] = sorted(
        {name for name, _ in DETECTORS} - set(selected))
    if scope_project_ids is not None:
        result["scoped_projects"] = len(scope_project_ids)
    return result


def _valid_feedback(prev):
    """Whether a stored suppression-feedback row (v2) can be extended in place."""
    return (isinstance(prev, dict) and prev.get("v") == 2
            and isinstance(prev.get("observations"), list)
            and all(isinstance(o, list) and len(o) == 3
                    and type(o[0]) in (int, float) and 0 <= o[0] < 1e12
                    and type(o[1]) is int and type(o[2]) is int
                    and 0 <= o[2] <= o[1] for o in prev["observations"])
            and ("overflow" not in prev or (
                isinstance(prev["overflow"], dict)
                and type(prev["overflow"].get("at")) in (int, float)
                and type(prev["overflow"].get("last_at")) in (int, float)
                and 0 <= prev["overflow"]["at"] <= prev["overflow"]["last_at"] < 1e12
                and type(prev["overflow"].get("dismissed_candidates")) is int
                and type(prev["overflow"].get("same_evidence_suppressed")) is int
                and 0 <= prev["overflow"]["same_evidence_suppressed"]
                <= prev["overflow"]["dismissed_candidates"]))
            and type(prev.get("dismissed_candidates")) is int
            and type(prev.get("same_evidence_suppressed")) is int
            and 0 <= prev["same_evidence_suppressed"] <= prev["dismissed_candidates"]
            and type(prev.get("at")) in (int, float)
            and type(prev.get("last_at")) in (int, float)
            and 0 <= prev["at"] <= prev["last_at"] < 1e12)


def _record_suppression_feedback(db, suppression, now):
    """Add this run's dismissed-candidate counts to the room's daily feedback row.

    Keep one daily row while retaining individual observation times for
    exact sub-day/as-of reads up to a fixed cap. Overflow keeps totals
    and its interval; crossing that interval remains explicitly partial."""
    day = datetime.fromtimestamp(now, JST).date().isoformat()
    for (pid, stype), (eligible, suppressed) in suppression.items():
        meta = json.dumps({"type": stype, "day": day})
        row = db.execute(
            "SELECT artifact_id,content FROM artifacts WHERE kind=? "
            "AND project_id=? AND meta=? ORDER BY artifact_id DESC LIMIT 1",
            (FEEDBACK_KIND, pid, meta)).fetchone()
        prev = None
        if row:
            try:
                prev = json.loads(row[1])
            except (ValueError, TypeError, RecursionError):
                prev = None
        if _valid_feedback(prev):
            prev["dismissed_candidates"] += eligible
            prev["same_evidence_suppressed"] += suppressed
            prev["last_at"] = max(now, prev["last_at"])
            prev["at"] = min(now, prev["at"])
            observation = next((o for o in prev["observations"] if o[0] == now), None)
            if observation is not None:
                observation[1] += eligible
                observation[2] += suppressed
            elif len(prev["observations"]) < FEEDBACK_OBSERVATION_LIMIT:
                prev["observations"].append([now, eligible, suppressed])
            else:
                overflow = prev.setdefault("overflow", {
                    "at": now, "last_at": now, "dismissed_candidates": 0,
                    "same_evidence_suppressed": 0})
                overflow["at"] = min(now, overflow["at"])
                overflow["last_at"] = max(now, overflow["last_at"])
                overflow["dismissed_candidates"] += eligible
                overflow["same_evidence_suppressed"] += suppressed
            db.execute(
                "UPDATE artifacts SET content=? WHERE artifact_id=?",
                (json.dumps(prev), row[0]))
            continue
        db.execute(
            "INSERT INTO artifacts(kind,project_id,content,meta,created_at) "
            "VALUES(?,?,?,?,?)",
            (FEEDBACK_KIND, pid, json.dumps({
                "v": 2, "type": stype, "at": now, "last_at": now,
                "dismissed_candidates": eligible,
                "same_evidence_suppressed": suppressed,
                "observations": [[now, eligible, suppressed]]}),
             meta, now))


def evaluate(ledger, cfg: dict, now: float | None = None,
             deadline: float | None = None, *,
             detector_names=None, input_fingerprint=None,
             scheduled: bool = False,
             _scope_project_ids=None, _watermark=None) -> dict:
    """Recompute candidates; append lifecycle transitions; enqueue
    notify intents for newly opened signals only when
    signals.notify===true. Returns counts and timings for the run log."""
    if scheduled:
        return _evaluate_scheduled(ledger, cfg, now=now, deadline=deadline,
                                   input_fingerprint=input_fingerprint)
    now = now if now is not None else time.time()
    th, policy_warnings = resolved_policy(ledger.db)
    sig_cfg = cfg.get("signals")
    notify = isinstance(sig_cfg, dict) and sig_cfg.get("notify") is True
    scoped = (frozenset(_scope_project_ids)
              if _scope_project_ids is not None else None)

    found_by = {}
    errors = []
    eval_id, eval_state = _eval_state(ledger.db)
    order = _detector_order(eval_state.get("next_start"), sig_cfg)
    if detector_names is not None:
        selected = set(detector_names)
        known = {name for name, _ in DETECTORS}
        if not selected <= known:
            raise ValueError("signal_detector_unknown")
        order = [item for item in order if item[0] in selected]
    remaining = set()
    detector_s = {}
    reads = SharedReads(ledger.db, now, th, project_ids=_scope_project_ids)
    for index, (stype, det) in enumerate(order):
        started = time.monotonic()
        if deadline is not None and started >= deadline:
            remaining = {name for name, _ in order[index:]}
            break
        try:
            found = dict(det(ledger.db, now, th, sig_cfg, reads))
        except Exception as e:
            errors.append(f"{stype}:{type(e).__name__}")
            continue
        finally:
            detector_s[stype] = round(max(0, time.monotonic() - started), 3)
        # merge only on full success: a half-scanned type must neither
        # open partial candidates nor resolve its existing signals
        found_by[stype] = found
    # merged/reported in DETECTORS order; the run order is a scheduling detail
    current = {}
    for name, _ in DETECTORS:
        current.update(found_by.get(name, {}))
    ran_types = set(found_by)
    deferred_types = [name for name, _ in DETECTORS if name in remaining]
    apply_started = time.monotonic()

    existing = (dict(iter_latest_signal_states(ledger.db, project_ids=scoped))
                if scoped is not None else latest_signal_states(ledger.db))
    if any(value is None for value in existing.values()):
        errors.append("signal_state_corrupt")

    opened = superseded = resolved = enqueued = dig_merged = 0
    newly = []
    suppression = {}
    state_after = dict(existing)
    total_open = None
    with ledger.db:
        for key, sig in current.items():
            if scoped is not None and sig.get("project_id") not in scoped:
                continue
            if key in existing and existing[key] is None:
                continue  # unknown latest state: never reopen/notify from history
            old = existing.get(key)
            same = old is not None and _same_evidence(old.get("evidence"), sig["evidence"])
            if old is not None and old["state"] == "dismissed":
                counts = suppression.setdefault((sig["project_id"], sig["type"]), [0, 0])
                counts[0] += 1
                counts[1] += same
            if old is None or old["state"] == "resolved" or (
                    old["state"] == "dismissed" and not same):
                # new signal, condition returned after resolution, or a
                # human dismissed an earlier evidence set that has since
                # changed — a genuinely new situation, open again
                sig.update(v=1, state="open", detected_at=now,
                           resolved_at=None,
                           lifecycle={"event": "reopened" if old else "opened",
                                      "at": now,
                                      "from_state": old["state"] if old else None})
                _insert(ledger.db, key, sig)
                state_after[key] = sig
                opened += 1
                newly.append((key, sig))
            elif old["state"] == "dismissed":
                pass   # human dismissed this exact evidence — stays down
            elif not same:
                # identity-level evidence moved on — supersede with a
                # fresh open row preserving the original detection time
                # (volatile context stays frozen at each detection)
                sig.update(v=1, state="open",
                           detected_at=old.get("detected_at", now),
                           resolved_at=None,
                           lifecycle={"event": "superseded", "at": now})
                _insert(ledger.db, key, sig)
                state_after[key] = sig
                superseded += 1
            # else: still open with identical evidence — nothing to write
        for key, old in existing.items():
            # resolve only types that actually ran this evaluation —
            # an unfinished or crashed detector must never turn
            # "not inspected" into a recorded "resolved" (the ledger
            # history is a review record, not a guess)
            # a dismissed key resolves too once its condition clears:
            # the dismissal covered that episode, and evidence such as
            # comm_concentration's bare project id would otherwise
            # silence every later recurrence in the room for good
            if (old is not None and key not in current
                    and old["state"] in ("open", "dismissed")
                    and old.get("type") in ran_types
                    and (scoped is None or old.get("project_id") in scoped)):
                row = dict(old, state="resolved", resolved_at=now,
                           lifecycle={"event": "resolved", "at": now},
                           resolution=_resolution(ledger.db, old, now, th, sig_cfg))
                row.pop("reopened_at", None)
                _insert(ledger.db, key, row)
                state_after[key] = row
                resolved += 1
        if notify:
            enqueued, dig_merged = _notify_opened(
                ledger, newly, now, th, sig_cfg)
        # resume at the first cut-off non-immediate detector next time
        next_start = next((name for name, _ in order if name in remaining
                           and _signal_tier(sig_cfg, name) != "immediate"), None)
        _save_eval_state(
            ledger.db, eval_id, eval_state, next_start,
            ran_types, deferred_types, errors, now,
            input_fingerprint=input_fingerprint,
            watermark=_watermark,
            update_ran_at=scoped is None)
        if not deferred_types and not errors:
            if scoped is None:
                signal_list_stats.write_open_counts_tx(
                    ledger.db, cfg, complete_eval_at(ledger.db), now, latest=state_after)
            else:
                total_open = signal_list_stats.update_open_counts_tx(
                    ledger.db, cfg, complete_eval_at(ledger.db),
                    scoped, state_after, now)
                if total_open is None:
                    full_latest = latest_signal_states(ledger.db)
                    signal_list_stats.write_open_counts_tx(
                        ledger.db, cfg, complete_eval_at(ledger.db), now, latest=full_latest)
                    total_open = sum(1 for s in full_latest.values()
                                     if s is not None and s.get("state") == "open")
        _record_suppression_feedback(ledger.db, suppression, now)
    if total_open is None:
        if scoped is None:
            total_open = len(current)
        else:
            full_latest = latest_signal_states(ledger.db)
            total_open = sum(1 for s in full_latest.values()
                             if s is not None and s.get("state") == "open")
    return {"open": total_open, "opened": opened,
            "superseded": superseded, "resolved": resolved,
            "notify_enqueued": enqueued,
            "notify_digest_merged": dig_merged,
            "notify_enabled": notify,
            "detectors_ran": sorted(ran_types), "errors": errors,
            "detectors_deferred": deferred_types,
            # seconds per attempted detector (failed ones too) and for the
            # lifecycle writes: where an evaluation's time went
            "detector_s": {name: detector_s[name] for name, _ in DETECTORS if name in detector_s},
            "apply_s": round(max(0, time.monotonic() - apply_started), 3),
            "warnings": policy_warnings}


def dismiss_reason_counts(db, project_id=None, *, since=None, until=None,
                          as_of=None) -> dict:
    """Human dismissals per signal type and reason code — every
    'dismissed' transition counts once; rows from before reason codes
    existed count as 'unclassified'. Read-only; no actor or free text.
    A dismissal is a label, not proof the signal was wrong."""
    from operation_contract import DISMISS_REASON_CODES
    out: dict = {}
    known_types = {name for name, _ in DETECTORS}
    where, params = (" AND project_id=?", (ARTIFACT_KIND, project_id)) if project_id is not None else (
        "", (ARTIFACT_KIND,))
    for (content_s,) in db.execute(
            "SELECT content FROM artifacts WHERE kind=? AND json_valid(content)"
            " AND json_extract(content,'$.state')='dismissed'" + where, params):
        c = json.loads(content_s)
        if not isinstance(c, dict):
            continue
        if since is not None or until is not None or as_of is not None:
            at = c.get("dismissed_at")
            if (not isinstance(at, (int, float)) or isinstance(at, bool)
                    or not 0 <= at < 1e12
                    or (since is not None and at < since)
                    or (until is not None and at >= until)
                    or (as_of is not None and at > as_of)):
                continue
        code = c.get("dismiss_reason_code")
        if code not in DISMISS_REASON_CODES:
            code = "unclassified"
        type_ = c.get("type")
        if not isinstance(type_, str) or type_ not in known_types:
            type_ = "unknown"
        by_type = out.setdefault(type_, {})
        by_type[code] = by_type.get(code, 0) + 1
    return out


def current_open(db, project_id=None, limit=50, *, excluded_project_ids=()):
    """Read-side listing used by mcs_view — open signals with evidence
    ids. Runs on the snapshot connection; no state is touched. The
    latest row per meta.key is the signal's current state."""
    latest = latest_signal_states(db)
    items = [{"key": k, "type": c.get("type"),
              "project_id": c.get("project_id"),
              "detected_at": c.get("detected_at"),
              "evidence": c.get("evidence"),
              "context": c.get("context"),
              "note": c.get("note")}
             for k, c in latest.items()
             if c is not None and c["state"] == "open"
             and (project_id is None or c["project_id"] == project_id)
             and c["project_id"] not in excluded_project_ids]
    items.sort(key=lambda i: -(i["detected_at"] or 0))
    # every detector evaluated since then; any finished run would hide deferral
    last_run = _complete_eval_at(_eval_state(db)[1])
    approved = approved_policy(db)          # one read for thresholds and provenance
    thresholds, policy_warnings = resolve_policy(approved)
    policy = None
    if approved is not None:
        aid, pc = approved
        policy = {"artifact_id": aid, "actor": pc["actor"],
                  "approved_at": pc.get("approved_at"),
                  "overrides": pc.get("policy")}
    return {"total": len(items), "returned": min(len(items), limit),
            "truncated": len(items) > limit, "items": items[:limit],
            "errors": ["signal_state_corrupt"] if any(
                state is None for state in latest.values()) else [],
            "pipeline_last_run_at": last_run,
            "thresholds": thresholds, "warnings": policy_warnings, "policy": policy}
