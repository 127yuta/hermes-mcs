"""extract_qc: Jev quality control over extract_llm artifacts.

Annotate-only audit of the current extraction, whichever lane produced it
(local, or the cloud re-extraction of stored posts). The drain's existing
guards (OFF mode, paused, project_ids and mid-run config recheck) apply
verbatim; the external-Jev circuit, daily budget and usage reservation apply
only to external Jev, while the local judge uses the local-model transport
and deadline — the job never mutates the extraction artifact and never
suppresses an item.
"""
from __future__ import annotations

from inference_version import CURRENT_VERSION, VERSION_KEY, is_current

import json
import math
import sys
import time
from collections import deque
from contextlib import suppress
from contextvars import ContextVar
from typing import NamedTuple

import mcs_util
from mcs_util import load_config, strict_json
from extraction_predicates import current_qc_pred, qc_source_id
from patient_read_scope import patient_scope_value_sql
import semantic_jev as jev
import semantic_runtime as runtime
import semantic_jev_window
from semantic_local_jev import LOCAL_MODEL_PREFIX
from semantic_policy import QC_ARTIFACT, QC_JOB_KIND, judge_meta, runtime_config, waits_for_jev_quota, local_judge

QC_MAX_ITEMS = 16
# Resumable answers bound to the extraction and question set, never a QC result.
QC_WAIT_KIND = "extract_qc_wait"
KIND_JEV_HEALTH_RECOVERY = "semantic_jev_health_recovery"
JEV_REQUESTS_POSITIVE_SQL = ("json_type(meta,'$.jev_requests')='integer' "
                             "AND json_extract(meta,'$.jev_requests')>0")
# Legacy external assessments may have no judge label or model name.
EXTERNAL_JUDGE_SQL = ("json_extract(meta,'$.judge') IS NOT 'local' "
                      f"AND COALESCE(model,'') NOT GLOB '{LOCAL_MODEL_PREFIX}*' "
                      f"AND COALESCE(json_extract(meta,'$.model'),'') NOT GLOB '{LOCAL_MODEL_PREFIX}*'")
# Audited sections in round-robin order; allergies come last so earlier
# extractions (which carry none) keep their exact question layout.
_QC_SECTIONS = ("vitals", "meds", "symptoms", "labs", "events", "allergies")
# Requests are audited after every question above (urgency included), with
# their own bound, so an extraction's earlier questions keep their ids, order
# and share of QC_MAX_ITEMS.
QC_REQUEST_SECTION = "requests"
QC_MAX_REQUEST_ITEMS = 4
# QC covers posts from the last 60 days. A pending job that ages past
# the window is reaped rather than evaluated late.
QC_REALTIME_MAX_AGE_S = 60 * 86400


def skipped_current(db, project_id, message_id, source_id, source_hash, version, scfg):
    """A skip is usable only for this extraction and without a known QC objection."""
    return _verified_skip_id(db, project_id, message_id, source_id, source_hash, version, scfg,
                             answerless=False) is not None


def _verified_skip_id(db, project_id, message_id, source_id, source_hash, version, scfg, *, answerless):
    """Validate the bounded history once. A change of judge also requires no partial answers."""
    rows = db.execute("SELECT content,meta,artifact_id FROM artifacts WHERE kind='extract_qc_skipped' "
                      "AND project_id=? AND message_id=? ORDER BY artifact_id DESC LIMIT 1025",
                      (project_id, message_id)).fetchall()
    source = db.execute("SELECT content FROM artifacts WHERE artifact_id=? AND kind='extract_llm' "
                        "AND project_id=? AND message_id=?", (source_id, project_id, message_id)).fetchone()
    if not rows or len(rows) > 1024 or source is None:
        return None
    try:
        extraction = strict_json(source[0])
        latest = None
        for row in rows:
            content, meta = strict_json(row[0]), strict_json(row[1])
            if not isinstance(meta, dict) or not is_current(meta):
                return None
            if meta.get("hash") != source_hash or meta.get("source_artifact_id") != source_id:
                continue
            if answerless and (type(meta["source_artifact_id"]) is not int or "fallback_from_policy" in meta):
                return None
            latest = latest or row[2]
            if not isinstance(content, dict) or (answerless and content.keys() != {"status", "reason"}):
                return None
            questions, _, _ = recorded_questions(extraction, content)
            if (content.get("status") != "SKIPPED"
                    or content.get("reason") not in jev.SKIP_REASONS
                    or type(meta.get("extract_version")) is not int or meta["extract_version"] != version):
                return None
            partial = content.get("partial_answers", {})
            if not isinstance(partial, dict) or set(partial) - set(questions):
                return None
            for qid, answer in partial.items():
                if not isinstance(answer, dict) or answer.get("type") != questions[qid].get("type"):
                    return None
                if answer["type"] == "noul":
                    value = answer.get("noul")
                    if type(value) not in (int, float) or not math.isfinite(value) or not scfg["match_threshold"] <= value <= 1:
                        return None
                elif (qid != "urg" or answer.get("choice") != extraction.get("urgency")
                      or type(answer.get("confidence")) not in (int, float)
                      or not math.isfinite(answer["confidence"])
                      or not scfg["match_threshold"] <= answer["confidence"] <= 1):
                    return None
        return latest
    except (ValueError, TypeError, KeyError, RecursionError, OverflowError):
        return None


def qc_scope_sql(now: float, msg: str = "m") -> tuple[str, tuple]:
    """Shared post-age eligibility for QC seeding, processing, and display."""
    # SQLite orders nonnumeric text and blobs above numbers. Retain the
    # inclusive age boundary and all finite future times, never infinity.
    return (f"(typeof({msg}.posted_at_ts) IN ('integer','real') AND {msg}.posted_at_ts BETWEEN ? AND ?)",
            (now - QC_REALTIME_MAX_AGE_S, sys.float_info.max))


def _drop_stale_qc(ledger, mid: int, current_hash: str, *, new_requests=0) -> None:
    """Keep the latest confirmed Jev recovery when replacing QC in the caller's transaction."""
    stale = "kind=? AND message_id=? AND json_valid(meta) AND json_extract(meta,'$.hash') != ?"
    params = (QC_ARTIFACT, mid, current_hash)
    if type(new_requests) is int and new_requests > 0:
        ledger.db.execute("DELETE FROM artifacts WHERE kind=?", (KIND_JEV_HEALTH_RECOVERY,))
        ledger.artifact_add_tx(KIND_JEV_HEALTH_RECOVERY, "{}", meta={"jev_requests": new_requests})
    else:
        # A pre-marker QC may be the only proof. Retain its id so an edit cannot overtake a later error.
        saved = ledger.db.execute(
            "UPDATE artifacts SET kind=?,project_id=NULL,message_id=NULL,content='{}',model='',"
            "meta=json_object('jev_requests',json_extract(meta,'$.jev_requests')) "
            f"WHERE artifact_id=(SELECT artifact_id FROM artifacts WHERE {stale} AND "
            f"json_extract(meta,'$.qc')='done' AND {JEV_REQUESTS_POSITIVE_SQL} AND {EXTERNAL_JUDGE_SQL} "
            "ORDER BY artifact_id DESC LIMIT 1)", (KIND_JEV_HEALTH_RECOVERY, *params))
        if saved.rowcount:
            ledger.db.execute(
                "DELETE FROM artifacts WHERE kind=? AND artifact_id != ("
                f"SELECT MAX(artifact_id) FROM artifacts WHERE kind=? AND json_valid(meta) AND {JEV_REQUESTS_POSITIVE_SQL})",
                (KIND_JEV_HEALTH_RECOVERY, KIND_JEV_HEALTH_RECOVERY))
    ledger.db.execute(f"DELETE FROM artifacts WHERE {stale}", params)


def _reduce_answers(partial, questions) -> dict | None:
    """Validated Jev answers to ``questions`` in their stored shape; None when any is malformed."""
    if not isinstance(partial, dict) or set(partial) - set(questions):
        return None
    reduced = {}
    for qid, answer in partial.items():
        if not isinstance(answer, dict):
            return None
        question = questions[qid]
        if question.get("type") == "noul":
            value = answer.get("noul")
            if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 1:
                return None
            reduced[qid] = {"type": "noul", "noul": value}
        else:
            choice, confidence = answer.get("choice"), answer.get("confidence")
            if (not isinstance(choice, str) or choice not in question.get("criteria", {})
                    or type(confidence) not in (int, float)
                    or not math.isfinite(confidence) or not 0 <= confidence <= 1):
                return None
            reduced[qid] = {"type": "choice", "choice": choice, "confidence": confidence}
    return reduced


class _QCWaitChanged(ValueError):
    """The selected owner or its answers could not be verified."""


def _wait_answers(db, pid, mid, binding, questions, scfg) -> dict:
    """Answers the latest wait row kept for exactly this extraction and question set."""
    row = db.execute("SELECT artifact_id,model,content,meta FROM artifacts WHERE kind=? AND project_id=? "
                     "AND message_id=? ORDER BY artifact_id DESC LIMIT 1",
                     (QC_WAIT_KIND, pid, mid)).fetchone()
    started = scfg.get("_qc_started") if scfg is not None else None
    if started is not None and (row is None or row["artifact_id"] != started):
        raise _QCWaitChanged
    if row is None:
        return {}
    try:
        content, meta = strict_json(row["content"]), strict_json(row["meta"])
    except (ValueError, TypeError, RecursionError) as error:
        if started is not None or str(row["model"]).startswith(LOCAL_MODEL_PREFIX):
            raise _QCWaitChanged from error
        return {}
    if not isinstance(meta, dict) or meta.get("source_artifact_id") != binding["source_artifact_id"]:
        if started is not None:
            raise _QCWaitChanged
        return {}
    bound = (is_current(meta) and type(meta["source_artifact_id"]) is int
             and type(meta.get("extract_version")) is int
             and {k: meta.get(k) for k in binding} == binding and isinstance(content, dict))
    reduced = _reduce_answers(content.get("answers"), questions) if bound else None
    local = "fallback_from_policy" in meta or str(row["model"]).startswith(LOCAL_MODEL_PREFIX)
    if scfg is not None and (local or started is not None or local_judge(scfg)):
        # Neither an explicit switch nor an incomplete proof may turn these
        # answers into the other judge's work. Leave the pending row intact.
        if (started is None or row["model"] != jev.model_in_use(scfg)
                or any(meta.get(k) != v for k, v in judge_meta(scfg).items())
                or reduced is None or content != {"answers": reduced}
                or (reduced or "answers_hash" in meta) and meta.get("answers_hash") != mcs_util.payload_hash(reduced)):
            raise _QCWaitChanged
    return reduced or {}


def _qc_seed(ledger, now: float, limit: int = 32, *, skip_mode: bool = False) -> int:
    """Queue extract_qc jobs for current extract_llm artifacts lacking a
    QC artifact for the same content hash and extractor generation.
    Re-extraction (hash change) or an extractor version bump re-pends
    the row; a pending/failed row for the SAME hash+version is left
    alone (failed rows return only through the bounded auto-revive in
    semantic_drain.revive_failed).
    Pending and exhausted jobs for the same extraction cannot consume
    the seed window. A changed extraction replaces their generation."""
    import extract_llm
    version = extract_llm.EXTRACT_VERSION
    scope, scope_params = qc_scope_sql(now)
    with ledger.db:
        ledger.db.execute(
            "DELETE FROM fetch_jobs WHERE kind=? AND state='pending'"
            " AND message_id IN (SELECT message_id FROM messages m"
            f"  WHERE NOT {scope})",
            (QC_JOB_KIND, *scope_params))
        cur = ledger.db.execute(f"""
          INSERT INTO fetch_jobs(kind,project_id,message_id,parent_id,
            payload,state,next_try,created_at,updated_at)
          SELECT ?, m.project_id, a.message_id, NULL,
            json_object('hash', json_extract(a.meta,'$.hash'),
                        '{VERSION_KEY}', '{CURRENT_VERSION}',
                        'ver', json_extract(a.meta,'$.extract_version'),
                        'source_artifact_id', a.artifact_id),
            'pending', ?, ?, ?
          FROM artifacts a JOIN messages m ON m.message_id=a.message_id
          WHERE a.artifact_id={qc_source_id(version=version)}
            AND CASE WHEN json_valid(a.meta) AND json_type(a.meta)='object'
                THEN json_extract(a.meta,'$.prefilter') IS NULL END
            AND {scope}
            AND NOT EXISTS(SELECT 1 FROM artifacts q
                           WHERE q.kind=? AND q.message_id=a.message_id
                             {current_qc_pred('q', version=version)})
            AND (NOT ? OR NOT EXISTS(SELECT 1 FROM artifacts s
                           WHERE s.kind='extract_qc_skipped' AND s.project_id=m.project_id
                             AND s.message_id=a.message_id AND json_valid(s.meta)
                             AND json_extract(s.meta,'$.hash')=m.content_hash
                             AND json_extract(s.meta,'$.extract_version')={version}
                             AND json_extract(s.meta,'$.source_artifact_id')=a.artifact_id
                             AND json_extract(s.meta,'$.{VERSION_KEY}')='{CURRENT_VERSION}'))
            AND NOT EXISTS(SELECT 1 FROM fetch_jobs j
                           WHERE j.kind=? AND j.message_id=a.message_id
                             AND j.state IN ('pending','failed')
                             AND CASE WHEN json_valid(j.payload) THEN
                               json_extract(j.payload,'$.source_artifact_id')
                                   =a.artifact_id
                               AND json_extract(j.payload,'$.hash')=m.content_hash
                               AND json_extract(j.payload,'$.ver')={version}
                               AND json_extract(j.payload,'$.{VERSION_KEY}')='{CURRENT_VERSION}'
                             ELSE 0 END)
          ORDER BY a.artifact_id DESC LIMIT ?
          ON CONFLICT(kind,project_id,message_id) DO UPDATE SET
            payload=excluded.payload,state='pending',attempts=0,
            next_try=excluded.next_try,updated_at=excluded.updated_at
          WHERE fetch_jobs.state='done' OR CASE
            WHEN json_valid(fetch_jobs.payload) THEN
              coalesce(json_extract(fetch_jobs.payload,'$.source_artifact_id'),0)
                !=json_extract(excluded.payload,'$.source_artifact_id')
              OR coalesce(json_extract(fetch_jobs.payload,'$.hash'),'')
                !=json_extract(excluded.payload,'$.hash')
              OR coalesce(json_extract(fetch_jobs.payload,'$.ver'),0)
                !=json_extract(excluded.payload,'$.ver')
              OR json_extract(fetch_jobs.payload,'$.{VERSION_KEY}') IS NOT '{CURRENT_VERSION}'
            ELSE 1 END
        """, (QC_JOB_KIND, now, now, now, *scope_params,
              QC_ARTIFACT, int(skip_mode), QC_JOB_KIND, limit))
    return cur.rowcount


_VITAL_JP = {"bt": "体温", "hr": "脈拍・心拍数", "rr": "呼吸数",
             "sbp": "収縮期血圧", "dbp": "拡張期血圧",
             "spo2": "SpO2(酸素飽和度)", "bs": "血糖値"}


# Medication changes, negated findings and severe symptoms are audited first
# when a section has more items than its share of QC_MAX_ITEMS.
_QC_IMPORTANT_ACTIONS = frozenset({"stop", "decrease", "increase", "change", "start"})


def _qc_important(section: str, item) -> bool:
    """Whether an extracted item is preferred within its section's share."""
    if not isinstance(item, dict):
        return False
    return (item.get("negated") is True
            or (section == "meds" and item.get("action") in _QC_IMPORTANT_ACTIONS)
            or (section == "symptoms" and item.get("severity") == "severe"))


def _qc_candidates(ex: dict):
    """Select a bounded round-robin audit, important items first, retaining original item indices."""
    pools = {}
    for section in _QC_SECTIONS:
        value = ex.get(section) or ([] if section != "vitals" else {})
        entries = value.items() if isinstance(value, dict) else enumerate(value)
        seen = set()
        pools[section] = deque()
        for index, item in entries:
            identity = json.dumps(item, sort_keys=True, ensure_ascii=False)
            if section == "events" and identity in seen:
                continue
            seen.add(identity)
            pools[section].append((index, item))
    # Each section's share of the cap depends only on the pool sizes; within
    # a section the important items take that share, kept in original order,
    # so an uncapped extraction's questions are exactly as before.
    share, sizes, n = dict.fromkeys(pools, 0), {s: len(p) for s, p in pools.items()}, QC_MAX_ITEMS
    while n > 0 and any(sizes.values()):
        for section in pools:
            if not sizes[section] or n <= 0:
                continue
            sizes[section] -= 1
            share[section] += 1
            n -= 1
    for section, pool in pools.items():
        ranked = sorted(range(len(pool)), key=lambda k: (not _qc_important(section, pool[k][1]), k))
        pools[section] = deque(pool[k] for k in sorted(ranked[:share[section]]))
    n = QC_MAX_ITEMS
    while n > 0 and any(pools.values()):
        for section, pool in pools.items():
            if not pool or n <= 0:
                continue
            index, item = pool.popleft()
            yield section, index, item
            n -= 1


def _qc_questions(ex: dict, *, with_requests: bool = True) -> tuple[dict, list, dict]:
    """Per-item support questions (noul) plus classification audits
    (choice). Returns (questions, layout, context_items): layout maps
    qid -> (section, index); context_items carries the extracted items
    as quoted DATA for state.context — never in the instruction channel
    (an evidence span is a verbatim quote of the message body, i.e.
    attacker-controlled text). Vitals join the audit with the vital KEY
    as index — a key mislabel ('脈は48' -> bs:48) reads as NO_MATCH.
    Requests follow the urgency question under their own bound."""
    questions, layout, ctx_items = {}, [], {}
    sequence = {section: 0 for section in (*_QC_SECTIONS, QC_REQUEST_SECTION)}

    def support(section, index, item):
        # Numeric IDs keep untrusted vital names out of instructions.
        qid = f"{section[0]}{sequence[section]}"
        sequence[section] += 1
        label = {"vitals": {index: item}} if section == "vitals" else item
        ctx_items[qid] = json.dumps(label, ensure_ascii=False)[:400]
        measurement = (_VITAL_JP.get(index, "測定")
                       if section == "vitals" else "項目")
        questions[qid] = jev.noul_question(
            f"state.context の id={qid} の抽出{measurement}は、対象の投稿本文に裏付けられているか",
            f"本文にこの{measurement}と値を裏付ける記述がある",
            f"本文にこの{measurement}と値を裏付ける記述がない")
        layout.append((qid, section, index))

    for section, index, item in _qc_candidates(ex):
        support(section, index, item)
    urg = ex.get("urgency")
    if urg in ("high", "routine", "unclear"):
        # The extracted class is compared with the answer afterwards, never
        # shown to the evaluator: the audit must not be anchored on it.
        questions["urg"] = jev.choice_question(
            "対象の投稿本文の緊急度として最も妥当なものを選ぶ",
            {"high": "早急な対応が必要な内容",
             "routine": "通常対応で足りる内容",
             "unclear": "本文だけでは判断できない"})
        layout.append(("urg", "urgency", -1))
    requests = ex.get(QC_REQUEST_SECTION) if with_requests else None
    if isinstance(requests, list):
        for index, item in enumerate(requests[:QC_MAX_REQUEST_ITEMS]):
            support(QC_REQUEST_SECTION, index, item)
    return questions, layout, ctx_items


def recorded_questions(ex: dict, record: dict) -> tuple[dict, list, dict]:
    """The question set a stored QC or skip record answered.

    A record made before requests were audited carries no requests answer and
    stays readable against the questions it was asked."""
    items = record.get("items") if isinstance(record, dict) else None
    partial = record.get("partial_answers") if isinstance(record, dict) else None
    asked = (any(isinstance(item, dict) and item.get("section") == QC_REQUEST_SECTION
                 for item in items) if isinstance(items, list) else False) \
        or (isinstance(partial, dict)
            and any(isinstance(qid, str) and qid.startswith(QC_REQUEST_SECTION[0]) for qid in partial))
    return _qc_questions(ex, with_requests=asked)


class _QCInput(NamedTuple):
    art: tuple
    extraction: dict
    questions: dict
    layout: list
    state: dict
    binding: dict
    answered: dict


class _MalformedQCInput(ValueError):
    """Only invalid extraction JSON and question construction fail the job."""


def _qc_input(db, job, now, *, scfg=None) -> _QCInput | None:
    """Read current extraction and resumable answers without claiming the job."""
    import extract_llm

    pid, mid = job["project_id"], job["message_id"]
    scope, scope_params = qc_scope_sql(now)
    msg = db.execute(
        f"SELECT content_hash,body_text,{scope} AS qc_eligible FROM messages m"
        " WHERE message_id=?", (*scope_params, mid)).fetchone()
    if msg is None:
        return None
    # A queued job whose post aged past the window is
    # completed without evaluation rather than audited late.
    if not msg["qc_eligible"]:
        return None
    source = db.execute(
        "SELECT a.artifact_id,a.content,json_extract(a.meta,'$.hash') AS hash "
        "FROM messages m JOIN artifacts a ON a.artifact_id="
        f"{qc_source_id(version=extract_llm.EXTRACT_VERSION)} "
        "WHERE m.message_id=?", (mid,)).fetchone()
    if source is None:
        return None
    art = (source["content"], source["hash"], source["artifact_id"])
    payload = runtime.parse_payload(job)
    if not is_current(payload) or payload.get("source_artifact_id") != art[2] \
            or payload.get("hash") != art[1] \
            or payload.get("ver") != extract_llm.EXTRACT_VERSION:
        return None  # the seed pass will queue the new extraction
    try:
        ex = json.loads(art[0] or "{}")
        if not isinstance(ex, dict):
            return None
        questions, layout, ctx_items = _qc_questions(ex)
    except (TypeError, ValueError, RecursionError) as error:
        raise _MalformedQCInput from error
    state = {"target": {"id": f"m{mid}", "role": "target",
                        "text": msg["body_text"]},
             "context": [{"id": qid, "role": "extracted_item",
                          "text": text}
                         for qid, text in ctx_items.items()]}

    # Only unanswered questions go to the verified owner on resumption.
    binding = {"hash": art[1], "source_artifact_id": art[2],
               "extract_version": extract_llm.EXTRACT_VERSION,
               "questions": mcs_util.payload_hash({"questions": questions, "state": state})}
    answered = _wait_answers(db, pid, mid, binding, questions, scfg)

    return _QCInput(art, ex, questions, layout, state, binding, answered)


def terminal_skip(db, token, payload, scfg):
    """Return the last answerless skip for this requeued extraction, never for unfinished work."""
    import extract_llm
    version = extract_llm.EXTRACT_VERSION
    pid, mid = token.project_id, token.message_id
    if (token.state != "pending" or type(payload.get("ver")) is not int or payload["ver"] != version
            or type(payload.get("source_artifact_id")) is not int):
        return None
    source = db.execute(
        "SELECT m.content_hash,a.artifact_id FROM messages m JOIN artifacts a "
        f"ON a.artifact_id={qc_source_id(version=version)} WHERE m.project_id=? AND m.message_id=? "
        "AND EXISTS (SELECT 1 FROM artifacts s WHERE s.project_id=m.project_id AND s.message_id=m.message_id "
        "AND s.kind='extract_qc_skipped')", (pid, mid)).fetchone()
    if source is None or payload.get("hash") != source[0] or payload["source_artifact_id"] != source[1]:
        return None
    return _verified_skip_id(db, pid, mid, source[1], source[0], version, scfg, answerless=True)


def automatic_judge(db, token, payload, scfg, candidate, *, unavailable, closed_by=None):
    """Keep each extraction on its first judge, including a prior quota wait.

    A terminal skip without any answer leaves no judge to keep.
    """
    pid, mid = token.project_id, token.message_id
    rows = db.execute("SELECT artifact_id,kind,model,meta FROM artifacts WHERE project_id=? AND message_id=? "
                      "AND (kind=? OR (? AND kind IN (?,?))) ORDER BY artifact_id DESC",
                      (pid, mid, QC_WAIT_KIND, unavailable, QC_ARTIFACT, "extract_qc_skipped"))
    for row in rows:
        meta = strict_json(row["meta"])
        if not isinstance(meta, dict):
            return None
        if type(meta.get("source_artifact_id")) is not int:
            if row["kind"] == QC_ARTIFACT and meta.get("hash") != payload.get("hash"):
                continue
            return None
        if meta["source_artifact_id"] != payload.get("source_artifact_id"):
            continue
        if (not is_current(meta) or meta.get("hash") != payload.get("hash")
                or meta.get("extract_version") != payload.get("ver") or row["kind"] == QC_ARTIFACT):
            return None
        if "fallback_from_policy" in meta:
            if (row["kind"] != QC_WAIT_KIND or row["model"] != jev.model_in_use(candidate)
                    or any(meta.get(k) != v for k, v in judge_meta(candidate).items())):
                return None
            return {**candidate, "_qc_started": row["artifact_id"]}
        if row["kind"] == "extract_qc_skipped" and closed_by is not None:
            continue
        # In particular, never replace partial external answers with a skip.
        return None if unavailable else scfg
    if not unavailable:
        return scfg
    if token.attempts or "retry_command_id" in payload:
        return None
    return candidate


def qc_work_due(db, scfg, now, due_by, *, checkpoint=None):
    """Whether a pending QC would ask the judge at least one question."""
    from mcs_queries import paused

    projects = scfg["project_ids"]
    scope, scope_params = qc_scope_sql(now)
    jobs = db.execute(
        "SELECT j.project_id,j.message_id,j.payload,j.attempts FROM fetch_jobs j "
        "JOIN messages m ON m.message_id=j.message_id AND m.project_id=j.project_id "
        f"WHERE j.kind=? AND j.state='pending' AND j.next_try<=? AND {scope}",
        (QC_JOB_KIND, due_by, *scope_params))
    for job in jobs:
        if checkpoint is not None:
            checkpoint()
        if projects is not None and job["project_id"] not in projects:
            continue
        if not 0 <= job["attempts"] < runtime.attempt_limit(runtime.parse_payload(job)):
            continue
        try:
            prepared = _qc_input(db, job, now)
        except (TypeError, ValueError, RecursionError, OverflowError):
            continue
        if prepared is None:
            continue
        if prepared.questions.keys() - prepared.answered.keys() and not paused(db, job["project_id"]):
            return True
    return False


# The managed client and reservation callback outlive the preparation of
# individual messages. Keep the exact job guard scoped to this evaluation,
# including nested calls, without mutating a shared client.
_active_qc = ContextVar("active_extract_qc", default=None)


def send_authorized(ledger, key, read_config, generation, *, project_id):
    """Recheck this evaluation after waiting for the writer or transport."""
    from semantic_policy import external_jev_send_allowed, jev_scope_excludes, semantic_config

    active = _active_qc.get()
    if active is None:
        return False
    owner, pid, guard = active
    if owner is not ledger or pid != project_id:
        return False
    live = read_config()
    if live is None or runtime.config_generation(live) != generation:
        return False
    policy, errors = semantic_config(live, key_present=bool(key))
    if (errors or policy["extract_qc"] != "annotate" or not external_jev_send_allowed(policy, key)
            or jev_scope_excludes(policy, project_id)):
        return False
    guard("jev_attempt", dispatch=True)
    return (not runtime.circuit_open(ledger)
            and (policy["until"] is None or time.time() < mcs_util.until_epoch(policy["until"]))
            and jev.quality_key_current(ledger, key))


def _process_qc_job(ledger, scfg: dict, job, jev_client,
                    deadline: float, reserve_fn=None,
                    cfg_path: str | None = None,
                    config_generation: str | None = None, *,
                    jev_transport=None, jev_timing=None, skip_reason=None, lane=None,
                    diagnostics=None) -> str:
    """One extract_qc job -> extract_qc artifact (annotate only).
    The job row transitions to 'done' inside the artifact commit tx —
    a claimed row must never be left re-claimable after its result
    landed. Returns 'done'|'deferred'|'retry'|'stale'|'failed'."""
    import extract_llm
    from semantic_job_run import judgment_stage

    if (jev_client is None and skip_reason is None) or scfg.get("extract_qc") != "annotate":
        return "deferred"
    token = runtime.JobToken.from_row(job)
    deadline = runtime.job_deadline(scfg, deadline)
    pid, mid = job["project_id"], job["message_id"]

    def done():
        return "done" if runtime.transition(ledger, token, "done") \
            else "stale"

    try:
        prepared = _qc_input(ledger.db, job, time.time(), scfg=scfg)
    except _QCWaitChanged:
        return "deferred"
    except _MalformedQCInput:
        return "failed"
    if prepared is None:
        return done()
    art, ex, questions, layout, state, binding, answered = prepared

    def guard(stage, *, dispatch=False):
        if skip_reason is not None and not local_judge(scfg):
            try:
                semantic_jev_window.verify_jev_skip(ledger, skip_reason, scfg, lane=lane, cfg_path=cfg_path,
                                                    key_reader=jev.quality_api_key)
            except (jev.JevError, ValueError):
                raise runtime.RuntimeOff(stage + ':jev_unverified') from None
        def current_source():
            # Check both original values, even if an edit left the stored
            # hash or artifact ID unchanged. A missing patient is not readable.
            match = ""
            args = (mid,)
            if dispatch or "_fallback_from_policy" in scfg:
                # Local history work must not widen the external QC send gate.
                access = patient_scope_value_sql(include_archived=not dispatch)
                match = (" AND m.project_id=? AND m.body_text IS ? AND a.content IS ?"
                         " AND EXISTS (SELECT 1 FROM patients p WHERE p.project_id=m.project_id"
                         f" AND ({access})=1)")
                args += (pid, state["target"]["text"], art[0])
            row = ledger.db.execute(
                "SELECT m.content_hash,a.artifact_id FROM messages m JOIN artifacts a "
                f"ON a.artifact_id={qc_source_id(version=extract_llm.EXTRACT_VERSION)} "
                "WHERE m.message_id=?" + match, args).fetchone()
            return f"{row[0]}:{row[1]}" if row else None
        # The final check already read a verified policy without waiting for
        # settings locks. Do not wait for them while holding the DB writer.
        runtime.guard(
            ledger, token, deadline=deadline,
            expected_config_generation=config_generation,
            require_patient=dispatch or "_fallback_from_policy" in scfg,
            expected_mode=scfg["mode"], cfg_path=None if dispatch else cfg_path,
            load_cfg=load_config, parse_cfg=runtime_config,
            source_fingerprint=f"{art[1]}:{art[2]}", current_source=current_source,
            stage=judgment_stage(ledger, scfg, stage, cfg_path))

    def drop_wait():
        ledger.db.execute("DELETE FROM artifacts WHERE kind=? AND project_id=? AND message_id=?",
                          (QC_WAIT_KIND, pid, mid))

    automatic = "_fallback_from_policy" in scfg
    saved = answered

    def save_wait(answers, stage):
        meta = {VERSION_KEY: CURRENT_VERSION, **binding, **judge_meta(scfg)}
        if automatic:
            meta["answers_hash"] = mcs_util.payload_hash(answers)
        with ledger.db:
            guard(stage)
            drop_wait()
            ledger.artifact_add_tx(QC_WAIT_KIND, json.dumps({"answers": answers}),
                                   project_id=pid, message_id=mid, model=jev.model_in_use(scfg), meta=meta)

    def keep_answers(partial):
        # A resumable row, never a result: the job stays pending.
        nonlocal saved
        reduced = _reduce_answers({**answered, **(partial or {})}, questions)
        if not reduced or reduced == saved:
            return
        save_wait(reduced, "qc:wait")
        saved = reduced

    def write(content, qc, extra=None):
        # stale QC rows for a superseded hash are replaced in the same tx;
        # the job transition lands here too so the row is never left
        # claimable after its result
        with ledger.db:
            guard('qc:write')
            drop_wait()
            meta = {VERSION_KEY: CURRENT_VERSION, "hash": art[1],
                    "extract_version": extract_llm.EXTRACT_VERSION,
                    "source_artifact_id": art[2], "qc": qc, **judge_meta(scfg), **(extra or {})}
            ledger.artifact_add_tx(
                QC_ARTIFACT, json.dumps(content, ensure_ascii=False),
                project_id=pid, message_id=mid, model=jev.model_in_use(scfg),
                meta=meta)
            external_requests = meta.get("jev_requests") if qc == "done" and not local_judge(scfg) else 0
            _drop_stale_qc(ledger, mid, art[1], new_requests=external_requests)
            if not runtime.transition_tx(ledger, token, "done"):
                raise runtime.RuntimeStale("qc:write")

    def write_skip(reason, partial):
        nonlocal skip_reason
        skip_reason = reason
        if skip_reason not in jev.SKIP_REASONS:
            return "deferred"
        reduced = _reduce_answers({**answered, **partial} if isinstance(partial, dict) else partial,
                                  questions)
        if reduced is None:
            return "failed"
        try:
            with ledger.db:
                guard('qc:skip')
                drop_wait()
                ledger.artifact_add_tx(
                    "extract_qc_skipped", json.dumps({"status": "SKIPPED", "reason": skip_reason,
                                                      **({"partial_answers": reduced} if reduced else {})}),
                    project_id=pid, message_id=mid,
                    meta={VERSION_KEY: CURRENT_VERSION, "hash": art[1],
                          "extract_version": extract_llm.EXTRACT_VERSION, "source_artifact_id": art[2]})
                if not runtime.transition_tx(ledger, token, "done"):
                    raise runtime.RuntimeStale('qc:skip')
        except runtime.RuntimeStale:
            return "stale"
        except (runtime.RuntimeOff, runtime.RuntimeBudget):
            return "deferred"
        if diagnostics is not None:
            diagnostics["jev_skip_reason"] = skip_reason
        return "done"

    if skip_reason is not None:
        return write_skip(skip_reason, {})

    unevaluated = None
    req0 = jev_client.requests_made
    client = runtime.bind_jev(jev_client, guard, reserve_fn, transport=jev_transport, timing=jev_timing,
                              config_path=cfg_path,
                              check_stop=lambda: semantic_jev_window.check_standing_stop(ledger, retryable=True))
    remaining = {qid: q for qid, q in questions.items() if qid not in answered}
    try:
        if automatic and "_qc_started" not in scfg and remaining:
            # Persist the owner before unlocking for the first call. On a
            # restart even a healthy Jev must leave this evaluation local.
            save_wait(answered, "qc:start")
        scope = _active_qc.set((ledger, pid, guard))
        try:
            out = (jev.evaluate_chunked(client, state, remaining, deadline,
                                        scfg["max_questions_per_request"],
                                        keep_answers if automatic else None)
                   if remaining else {"answers": {}})
        finally:
            _active_qc.reset(scope)
    except jev.JevError as error:
        with suppress(Exception):
            jev_client.last_error = error
        from semantic_audit_rules import jev_skip_reason
        # A failed local call must keep its local owner for bounded retry.
        # A Jev skip would drop that owner and re-seed it on recovery.
        reason = None if automatic else jev_skip_reason(error)
        quota_wait = reason == "daily_budget" and waits_for_jev_quota(scfg, lane, QC_JOB_KIND)
        if quota_wait or automatic:
            try:
                keep_answers(getattr(error, "partial_answers", None))
            except runtime.RuntimeStale:
                return "stale"
            except (runtime.RuntimeOff, runtime.RuntimeBudget):
                return "deferred"
        if quota_wait:
            if diagnostics is not None:
                diagnostics["jev_wait"] = reason
            return "deferred"
        if reason is not None and hasattr(error, "partial_answers"):
            return write_skip(reason, error.partial_answers)
        cls = jev.failure_class(error)
        if cls == "resource":
            return "deferred"
        if cls == "retry":
            return "retry"
        # permanent failure: record why QC could not run instead of
        # retrying forever — the extraction artifact itself is untouched
        try:
            guard("qc:write")
        except runtime.RuntimeStale:
            return "stale"
        except (runtime.RuntimeOff, runtime.RuntimeBudget):
            return "deferred"
        unevaluated = error.kind
    except runtime.RuntimeStale:
        return "stale"
    except (runtime.RuntimeOff, runtime.RuntimeBudget, runtime.LLMNotSent):
        return "deferred"
    if unevaluated is not None:
        # a failed CAS here propagates, as it always has for this path
        write({"qc": "unevaluated", "reason": unevaluated}, "unevaluated")
        return "done"
    answers = {**answered, **out["answers"]}
    items, urgency = [], None
    for qid, section, i in layout:
        ans = answers.get(qid)
        if ans is None:
            continue
        if section == "urgency":
            urgency = {"extracted": ex.get("urgency"),
                       "jev": ans.get("choice"),
                       "confidence": ans.get("confidence")}
        else:
            src = ex.get(section)
            item = (src.get(i) if isinstance(src, dict)
                    else (src or [])[i])
            items.append({"section": section, "index": i,
                          "item": ({section: {i: item}}
                                   if section == "vitals" else item),
                          # NO_MATCH means 'not supported by this
                          # text', never 'the fact does not exist'
                          "verdict": jev.verdict_for(
                              ans.get("noul", 0.0),
                              scfg["match_threshold"],
                              scfg["nomatch_threshold"]),
                          "noul": ans.get("noul")})
    by_field = {}
    for field in (*_QC_SECTIONS, "requests", "summary", "points", "urgency"):
        value = ex.get(field)
        total = len(value) if isinstance(value, list | dict) \
            else int(isinstance(value, str) and bool(value))
        checked = sum(item["section"] == field for item in items)
        if field == "urgency":
            checked = int(urgency is not None)
        by_field[field] = {"checked": checked, "total": total,
                           "unchecked": total - checked}
    total_items = sum(v["total"] for v in by_field.values())
    checked_items = sum(v["checked"] for v in by_field.values())
    content = {"qc": "done", "items": items,
               "coverage": {"checked": checked_items, "total": total_items,
                            "unchecked": total_items - checked_items,
                            "capped": sum(by_field[s]["total"] for s in _QC_SECTIONS)
                                > QC_MAX_ITEMS
                                or by_field[QC_REQUEST_SECTION]["total"] > QC_MAX_REQUEST_ITEMS,
                            "by_field": by_field}}
    if urgency is not None:
        content["urgency"] = urgency
    try:
        guard("qc:write")
        write(content, "done", {"jev_requests": jev_client.requests_made - req0})
    except runtime.RuntimeStale:
        return "stale"
    except (runtime.RuntimeOff, runtime.RuntimeBudget):
        return "deferred"
    return "done"
