"""既存の薬学的課題に結ぶ根拠を人が選ぶ。別件・保留・採用は同じ課題の同じ範囲と版に限る。"""
from __future__ import annotations

from contextlib import nullcontext
from itertools import chain
import json
import time

import homecare_records as records
from homecare_store import Conflict, audit, read_snapshot, transaction
from mcs_util import payload_hash
import pharmacy_problem_sources as evidence
import pharmacy_problems as problems
import pharmacy_wishes

_KEYS = ("kind", "source_id", "row_key", "source_version")
_DECISIONS = ("separate", "hold", "adopt")


def _problem(db, patient, params):
    problem = problems._get(db, patient, params.get("problem"))
    records.require_same_version(problem, records.record_id(params.get("version")))
    if problem["status"] != "tracking":
        raise Conflict("bad_transition")
    return problem


def _references(db, problem):
    links = db.execute(
        "SELECT link_id,kind,source_id,row_key,source_version FROM pharmacy_problem_links "
        "WHERE problem_id=? AND removed_at IS NULL", (problem["problem_id"],))
    return {(link["kind"], link["source_id"], link["row_key"]): link for link in links}


def _reasons(db, problem, kind, sources):
    """Only exact identifiers, current prescription codes and explicit dates contribute matches."""
    patient = problem["patient_id"]
    ref = problem["problem_id"]
    matches = {}
    ids = json.dumps([row["source_id"] for row in sources])
    if kind == "prescription":
        for row in db.execute("""
            WITH linked AS (
                SELECT l.drug_code,l.code_system,p.prescription_id FROM pharmacy_problem_links a
                JOIN pharmacy_prescriptions p ON p.prescription_id=a.source_id AND p.version=a.source_version
                JOIN pharmacy_prescription_lines l ON l.prescription_id=p.prescription_id AND l.position=a.row_key
                WHERE a.kind='prescription' AND a.problem_id=? AND a.removed_at IS NULL
                AND p.patient_id=? AND p.voided_at IS NULL)
            SELECT l.prescription_id,l.position FROM pharmacy_prescription_lines l
            WHERE l.prescription_id IN (SELECT value FROM json_each(?)) AND l.drug_code!=''
            AND EXISTS (SELECT 1 FROM linked a WHERE a.drug_code=l.drug_code AND a.code_system=l.code_system)""",
                              (ref, patient, ids)):
            matches[tuple(row)] = "関連する処方と薬のコードが一致"
    elif kind in ("record", "inquiry", "carryover"):
        table, key, visit = {"record": ("pharmacy_visit_records", "record_id", "visit_id"),
                             "inquiry": ("pharmacy_inquiries", "inquiry_id", "visit_id"),
                             "carryover": ("visit_carryovers", "carryover_id", "from_visit_id")}[kind]
        for row in db.execute(
                f"SELECT r.{key} FROM {table} r JOIN visits v ON v.visit_id=r.{visit} AND v.patient_id=r.patient_id "
                "JOIN pharmacy_problem_links a ON a.source_id=v.visit_id AND a.source_version=v.version "
                f"WHERE r.patient_id=? AND r.{key} IN (SELECT value FROM json_each(?)) AND a.problem_id=? "
                "AND a.kind='visit' AND a.removed_at IS NULL AND v.status='done'", (patient, ids, ref)):
            matches[row[0], 0] = "関連する訪問と同じ回"
    return matches


def _older_holds(db, patient, reader, prior, recent):
    """Recheck only outstanding references outside the latest posts, never a room's history."""
    on_page = {(r["row_key"], r["source_id"]) for r in recent}
    pending = {}
    for choice in reversed(prior.values()):
        if choice["decision"] == "hold" and (choice["row_key"], choice["source_id"]) not in on_page:
            pending[tuple(choice[k] for k in _KEYS)] = choice
    refs = list(pending.values())
    for start in range(0, len(refs), evidence.PAGE):
        for row, _ in evidence.resolve(db, patient, reader, refs[start:start + evidence.PAGE]):
            if row:
                yield row


def _collect(db, patient, problem, ctx, params):
    post = params.get("kind") == "post"
    offset = records.page_offset(params) if post else 0
    page = evidence.candidates(db, patient, ctx.care_events, dict(params, offset=0) if post else params)
    sources = page["items"]
    facts = problems.post_facts(db, patient, ctx) if sources and post else {}
    links = _references(db, problem)
    matches = _reasons(db, problem, params["kind"], sources)
    prior = {row["candidate_key"]: row for row in db.execute(
        "SELECT candidate_key,decision,version,link_id,kind,source_id,row_key,source_version,fact_key "
        "FROM pharmacy_problem_choices c WHERE patient_id=? AND problem_id=? AND kind=? "
        "AND NOT EXISTS (SELECT 1 FROM pharmacy_problem_choices n WHERE n.problem_id=c.problem_id "
        "AND n.candidate_key=c.candidate_key AND n.version>c.version) "
        "ORDER BY choice_id", (patient, problem["problem_id"], params["kind"]))}
    scoped_posts = {tuple(r[k] for k in _KEYS) for r in prior.values() if r["fact_key"]}
    older = _older_holds(db, patient, ctx.care_events, prior, sources) if post and sources else ()
    result = {}
    count = 0
    for row, held_only in chain(((r, True) for r in older), ((r, False) for r in sources)):
        selected = False
        ref = {k: row[k] for k in _KEYS}
        linked = links.get((ref["kind"], ref["source_id"], ref["row_key"]))
        reference = tuple(ref.values())
        # A lost observation cannot widen a previous selection or rejection to the whole post.
        scopes = facts.get(reference, {} if reference in scoped_posts else {"": None})
        for fact_key, fact in scopes.items():
            scoped = fact["version"] if fact else 0
            key = payload_hash([patient, problem["problem_id"], ref, fact_key, scoped])
            last = prior.get(key)
            same = linked and linked["source_version"] == ref["source_version"]
            if held_only and (not last or last["decision"] != "hold"):
                continue
            if last and last["decision"] == "separate":
                continue
            if same and (not fact or last and last["link_id"] == linked["link_id"]):
                continue
            # Count only visible sources. Keep all facts from one post on the same page.
            if post:
                if not selected:
                    selected = True
                    count += 1
                if count <= offset:
                    continue
                if count > offset + evidence.PAGE:
                    return {"items": list(result.values()), "more": True, "state": page["state"]}
            reasons = []
            if linked and not same:
                reasons.append("以前の関連付けを解除してから選び直してください")
            if fact and fact["disputed"]:
                reasons.append("同じ場面で異なる記録あり・未整理")
            if same:
                reasons.append("同じ投稿の別の事実を確認")
            match = matches.get((ref["source_id"], ref["row_key"]))
            if match:
                reasons.append(match)
            day = (fact.get("observed_day") or "") if fact else (row["occurred"] or "")[:10]
            started = problem["started_on"]
            if started and day and day[:len(started)] >= started:
                reasons.append("課題の開始月以降" if len(started) == 7 else "課題の開始日以降")
            result[key] = dict(key=key, source=ref, fact_key=fact_key, scope_version=scoped,
                               reasons=reasons or ["同じ患者の記録・関連は未確認"],
                               day=day, excerpt=(fact["text"] if fact else row["situation"] or row["action"] or "")[:150],
                               label=fact["label"] if fact else "", link_id=linked["link_id"] if same else None,
                               blocked=bool(linked and not same), held=bool(last and last["decision"] == "hold"),
                               version=last["version"] if last else 0)
    return {"items": list(result.values()), "more": page["more"], "state": page["state"]}


def read(db, params, ctx):
    patient = records.record_id(params.get("patient"))
    with nullcontext() if db.in_transaction else read_snapshot(db):
        pharmacy_wishes.reader(db, patient, ctx)
        problem = _problem(db, patient, params)
        data = _collect(db, patient, problem, ctx, params)
        if "key" in params:
            row = next((r for r in data["items"] if r["key"] == params["key"]), None)
            if row is None:
                raise Conflict("version_conflict")
            data = {"key": row["key"], "source": evidence.checked(db, patient, ctx.care_events, row["source"], full=True)}
        return dict(data, patient_id=patient, problem_id=problem["problem_id"], problem_version=problem["version"])


def _adopt(db, problem, row, ctx, now):
    if row["blocked"]:
        raise Conflict("version_conflict")
    if row["link_id"]:
        # Another fact in this immutable post shares one P1 link and keeps its own decision.
        evidence.checked(db, problem["patient_id"], ctx.care_events, row["source"])
        return row["link_id"]
    relation = {"prescription": "prescription", "inquiry": "action"}.get(row["source"]["kind"], "observation")
    before, after = problems._change_link(db, problem, {"source": row["source"], "relation": relation}, "link", ctx, now)
    audit(db, ctx.actor, "pharmacy.problem.link", problem["problem_id"], before, after)
    return after["link_id"]


def write(db, body, op, ctx):
    """Recheck the displayed candidate and its patient under the P1 write lock before making a link."""
    if records.unknown_fields(body, ("patient", "actor", "problem", "version", "kind", "offset", "key",
                                     "decision", "expected_version")) or body.get("decision") not in _DECISIONS:
        raise records.InvalidFields(["decision"])
    with transaction(db):
        patient = pharmacy_wishes.writer(db, body, ctx)
        problem = _problem(db, patient, body)
        page = _collect(db, patient, problem, ctx, body)
        row = next((r for r in page["items"] if r["key"] == body.get("key")), None)
        if row is None or row["held"] and body["decision"] == "hold":
            raise Conflict("version_conflict")
        records.require_same_version(row, body.get("expected_version"))
        now = time.time()
        link_id = None
        if body["decision"] == "adopt":
            link_id = _adopt(db, problem, row, ctx, now)
            db.execute("UPDATE pharmacy_problems SET version=version+1,updated_at=?,updated_by=? WHERE problem_id=?",
                       (now, ctx.actor, problem["problem_id"]))
        fields = dict(row["source"], patient_id=patient, problem_id=problem["problem_id"], problem_version=problem["version"],
                      candidate_key=row["key"], fact_key=row["fact_key"], scope_version=row["scope_version"],
                      decision=body["decision"], link_id=link_id, version=row["version"] + 1, actor=ctx.actor, created_at=now)
        ident = db.execute(f"INSERT INTO pharmacy_problem_choices({','.join(fields)}) "
                           f"VALUES({','.join('?' for _ in fields)})", tuple(fields.values())).lastrowid
        audit(db, ctx.actor, "pharmacy.problem.decide", ident, None, fields)
        return {"record": dict(fields, choice_id=ident)}
