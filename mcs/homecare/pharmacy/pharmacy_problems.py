"""薬剤師が明示した患者の課題と、選択した根拠の履歴。処方・報告書・申し送りは更新しない。"""
from __future__ import annotations

import json
import time

import homecare_records as records
from homecare_store import Conflict, audit, transaction
import pharmacy_care_plans
import pharmacy_change_reasons as reasons
import pharmacy_problem_sources as evidence
import pharmacy_state_review
import pharmacy_wishes
from snapshot_access import table_exists
from pharmacy_staff import require_pharmacist

_FIELDS = ("title", "assessment", "started_on", "precision", "assignee")
_RELATIONS = ("observation", "prescription", "action", "review")
_EXTRA = {"create": ("values",), "update": ("values",), "close": ("reason",), "reopen": (),
          "link": ("source", "relation"), "unlink": ("link_id", "expected_link_version")}


def _patient(db, params):
    patient = records.record_id(params.get("patient"))
    records.get(db, "patient", patient)
    return patient


def _get(db, patient, ident):
    row = db.execute("SELECT p.*,s.name AS assignee_name FROM pharmacy_problems p JOIN staff s ON s.staff_id=p.assignee "
                     "WHERE p.patient_id=? AND p.problem_id=?", (patient, records.record_id(ident))).fetchone()
    if not row:
        raise ValueError("not_found")
    return dict(row)


def list_problems(db, params, ctx):
    """No assessments, linked records or MCS reads on the first page."""
    patient = _patient(db, params)
    status = params.get("status", "tracking")
    if status not in ("tracking", "closed"):
        raise ValueError("bad_request")

    def fetch(limit, offset):
        return [dict(row) for row in db.execute(
            "SELECT problem_id,title,status,version,started_on,updated_at FROM pharmacy_problems "
            "WHERE patient_id=? AND status=? ORDER BY problem_id DESC LIMIT ? OFFSET ?", (patient, status, limit, offset))]

    closed = db.execute("SELECT COUNT(*) FROM pharmacy_problems WHERE patient_id=? AND status='closed'",
                        (patient,)).fetchone()[0]
    return {"closed_count": closed, **records.page(fetch, params, size=evidence.PAGE)}


def sources(db, params, ctx):
    patient = _patient(db, params)
    if "link" not in params:
        if "source_id" in params:
            return {"source": evidence.preview(db, patient, ctx.care_events, params)}
        return evidence.candidates(db, patient, ctx.care_events, params)
    problem = _get(db, patient, params.get("id"))
    records.require_same_version(problem, records.record_id(params.get("version")))
    link = _live(db, problem, params["link"])
    source = evidence.checked(db, patient, ctx.care_events, link, full=True)
    if source["kind"] == "prescription":
        source["linked_at"] = link["created_at"]
        source["change_reasons"] = _linked_reasons(db, source, ctx)
    return {"source": source}


def _linked_reasons(db, source, ctx):
    """Read only the selected edition and line, as recorded when the problem link was made."""
    rx, cutoff = source["original"], source["linked_at"]
    patient = rx["patient_id"]
    # The prescription itself is available to a wider audience than the clinical reasons.
    try:
        pharmacy_wishes.reader(db, patient, ctx)
    except ValueError as error:
        if str(error) in ("auth_required", "actor_required", "pharmacist_required"):
            return None
        raise
    if not table_exists(db, "pharmacy_change_reasons"):
        return None
    # Reuse the change history's withdrawal and quotation checks without loading later outcomes.
    sources = reasons._sources(db, patient, [rx["prescription_id"]])
    history, _ = reasons._history(db, rx, sources, rx["version"], source["row_key"], None)
    items = [row for row in history if row["created_at"] <= cutoff
             and (row.get("cancelled_at") is None or row["cancelled_at"] > cutoff)]
    selected = {}
    for row in items:
        key = row["cause_id"]
        if key is None or row["state"] in ("unavailable", "withdrawn"):
            continue
        original = sources[key]
        target = selected.setdefault(key, dict(original, fields={}))
        if row["source_quote"]:
            field = row["source_field"]
            target["fields"][field] = original["fields"][field]
    return {"items": items, "sources": list(selected.values())}


def post_facts(db, patient, ctx):
    """Include earlier cited facts beyond the first page of the observation screen."""
    states = pharmacy_state_review.read(db, {"patient": patient, "archive": "1"}, ctx)
    groups = {}
    for row in states["items"]:
        ref = row["source"]
        if ref["kind"] == "post":
            key = (ref["kind"], ref["source_id"], ref["row_key"], ref["source_version"])
            groups.setdefault(key, {})[row["key"]] = row
    return groups


def _selected_facts(db, patient, links, ctx):
    ids = [link["link_id"] for link in links if link["kind"] == "post"]
    if not ids or not table_exists(db, "pharmacy_problem_choices"):
        return {}
    rows = db.execute("SELECT * FROM pharmacy_problem_choices WHERE patient_id=? AND fact_key!='' "
                      "AND link_id IN (SELECT value FROM json_each(?)) ORDER BY choice_id", (patient, json.dumps(ids))).fetchall()
    if not rows:
        return {}
    facts = post_facts(db, patient, ctx)
    excerpts = {}
    for row in rows:
        key = (row["kind"], row["source_id"], row["row_key"], row["source_version"])
        fact = facts.get(key, {}).get(row["fact_key"])
        selected = excerpts.setdefault(row["link_id"], [])
        if fact and fact["version"] == row["scope_version"]:
            selected.append(fact["text"])
    return excerpts


def _timeline(db, problem, params, ctx):
    order = params.get("order", "occurred")
    kind = params.get("kind", "")
    start, end = params.get("from", ""), params.get("to", "")
    if (order not in ("occurred", "recorded") or kind not in ("", *evidence.KINDS)
            or any(day != "" and not records.calendar_date(day) for day in (start, end))
            or start and end and start > end):
        raise ValueError("bad_request")
    if "version" in params or records.page_offset(params):
        records.require_same_version(problem, records.record_id(params.get("version")))

    def fetch(limit, offset):
        return [dict(row) for row in db.execute(
            "SELECT * FROM pharmacy_problem_links WHERE problem_id=? AND removed_at IS NULL "
            f"AND (?='' OR kind=?) AND ({order}='' OR ({order}>=? AND {order}<=?)) "
            f"ORDER BY {order} DESC,link_id DESC LIMIT ? OFFSET ?",
            (problem["problem_id"], kind, kind, start, (end or "9999-12-31") + "Z", limit, offset))]

    page = records.page(fetch, params, size=evidence.PAGE)
    rows = evidence.resolve(db, problem["patient_id"], ctx.care_events, page["items"])
    excerpts = _selected_facts(db, problem["patient_id"], page["items"], ctx)
    items = []
    for link, (source, change) in zip(page["items"], rows):
        if source and link["link_id"] in excerpts:
            selected = excerpts[link["link_id"]]
            source = dict(source, situation=" ／ ".join(selected)) if selected else None
        item = {"link_id": link["link_id"], "version": link["version"], "relation": link["relation"],
                "kind": link["kind"], "stale": source is None}
        if change:
            item["version_change"] = change
        if source:
            item.update(occurred=source["occurred"], recorded=source["recorded"])
            if source["kind"] == "prescription":
                item.update({key: source[key] for key in ("source_id", "source_version", "row_key")})
            for key in ("situation", "action", "result"):
                value = source[key] or ""
                item[key] = value[:100] + ("…" if len(value) > 100 else "")
        items.append(item)
    return {"items": items, "more": page["more"]}


def detail(db, params, ctx):
    problem = _get(db, _patient(db, params), params.get("id"))
    if params.get("plan") == "1":
        records.require_same_version(problem, records.record_id(params.get("version")))
        return {"plan": pharmacy_care_plans.current(db, problem["patient_id"])}
    if params.get("history") == "1":
        def fetch(limit, offset):
            return [dict(json.loads(row["snapshot_json"]), action=row["action"], actor_name=row["name"])
                    for row in db.execute(
                        "SELECT r.action,r.snapshot_json,s.name FROM pharmacy_problem_revisions r "
                        "JOIN staff s ON s.staff_id=json_extract(r.snapshot_json,'$.updated_by') "
                        "WHERE r.problem_id=? ORDER BY r.version DESC LIMIT ? OFFSET ?", (problem["problem_id"], limit, offset))]
        records.require_same_version(problem, records.record_id(params.get("version")))
        return records.page(fetch, params, size=evidence.PAGE)
    timeline = _timeline(db, problem, params, ctx)
    confirmed = db.execute("SELECT MAX(created_at) FROM pharmacy_problem_revisions WHERE problem_id=?",
                           (problem["problem_id"],)).fetchone()[0]
    # A closed problem keeps its evidence, but no longer proposes the linked notes as follow-up work.
    follow_up = (evidence.outstanding(db, problem["patient_id"], problem["problem_id"])
                 if problem["status"] == "tracking" else {"outstanding": 0, "next_check": None})
    return {"problem": problem, "confirmed_at": confirmed, **follow_up, **timeline}


def _values(db, values, registry):
    if not isinstance(values, dict):
        raise records.InvalidFields(["values"])
    bad = records.unknown_fields(values, _FIELDS)
    title = records.text_field(values, bad, "title", 80, required=True)
    assessment = records.text_field(values, bad, "assessment", 1000, required=True)
    day = values.get("started_on", "")
    precision = values.get("precision")
    if not (precision == "unknown" and day == "" or precision == "day" and records.calendar_date(day)
            or precision == "month" and records.calendar_month(day) and records.calendar_date(day + "-01")):
        bad.append("started_on")
    if bad:
        raise records.InvalidFields(bad)
    assignee = records.record_id(values.get("assignee"))
    require_pharmacist(db, assignee, registry)
    return title, assessment, day, precision, assignee


def _live(db, problem, link_id):
    row = db.execute("SELECT * FROM pharmacy_problem_links WHERE problem_id=? AND link_id=? AND removed_at IS NULL",
                     (problem["problem_id"], records.record_id(link_id))).fetchone()
    if row is None:
        raise Conflict("version_conflict")
    return dict(row)


def _change_link(db, problem, body, action, ctx, now):
    ident = problem["problem_id"]
    if action == "link":
        relation = body.get("relation")
        if relation not in _RELATIONS:
            raise records.InvalidFields(["relation"])
        ref = body.get("source")
        if not isinstance(ref, dict) or records.unknown_fields(ref, ("kind", "source_id", "row_key", "source_version")):
            raise records.InvalidFields(["source"])
        source = evidence.checked(db, problem["patient_id"], ctx.care_events, ref)
        ref = (ident, source["kind"], source["source_id"], source["row_key"])
        if db.execute("SELECT 1 FROM pharmacy_problem_links WHERE problem_id=? AND kind=? AND source_id=? AND row_key=? "
                      "AND removed_at IS NULL", ref).fetchone():
            raise Conflict("version_conflict")
        link_id = db.execute(
            "INSERT INTO pharmacy_problem_links(problem_id,kind,source_id,row_key,source_version,relation,occurred,"
            "recorded,created_by,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (*ref, source["source_version"], relation, source["occurred"], source["recorded"], ctx.actor, now, now)).lastrowid
        before = None
        after = _live(db, problem, link_id)
    else:
        before = _live(db, problem, body.get("link_id"))
        records.require_same_version(before, body.get("expected_link_version"))
        link_id = before["link_id"]
        db.execute("UPDATE pharmacy_problem_links SET removed_at=?,removed_by=?,updated_at=?,version=version+1 "
                   "WHERE link_id=?", (now, ctx.actor, now, link_id))
        after = dict(before, removed_at=now, removed_by=ctx.actor, updated_at=now, version=before["version"] + 1)
    return before, after


def write(db, body, op, ctx):
    """A problem version also covers its set of active references, including removal."""
    action = op.removeprefix("problem.")
    keys = () if action == "create" else ("id", "expected_version")
    if records.unknown_fields(body, ("actor", "patient_id", *keys, *_EXTRA[action])):
        raise records.InvalidFields(["values"])
    with transaction(db):
        require_pharmacist(db, ctx.actor, ctx.registry)
        if ctx.staff_id is not None and ctx.staff_id != ctx.actor:
            raise ValueError("actor_required")
        patient = records.record_id(body.get("patient_id"))
        records.get(db, "patient", patient)
        now = time.time()
        before = None
        if action == "create":
            values = _values(db, body.get("values"), ctx.registry)
            ident = db.execute(
                "INSERT INTO pharmacy_problems(patient_id,title,assessment,started_on,precision,assignee,status,reason,"
                "created_by,updated_by,created_at,updated_at) VALUES (?,?,?,?,?,?,'tracking','',?,?,?,?)",
                (patient, *values, ctx.actor, ctx.actor, now, now)).lastrowid
        else:
            before = _get(db, patient, body.get("id"))
            records.require_same_version(before, body.get("expected_version"))
            ident = before["problem_id"]
            if (action == "reopen") != (before["status"] == "closed"):
                raise ValueError("bad_transition")
            if action == "update":
                values = _values(db, body.get("values"), ctx.registry)
                db.execute("UPDATE pharmacy_problems SET title=?,assessment=?,started_on=?,precision=?,assignee=? "
                           "WHERE problem_id=?", (*values, ident))
            elif action in ("close", "reopen"):
                bad = []
                reason = records.text_field(body, bad, "reason", 200, required=action == "close")
                if bad:
                    raise records.InvalidFields(bad)
                db.execute("UPDATE pharmacy_problems SET status=?,reason=? WHERE problem_id=?",
                           ("closed" if action == "close" else "tracking", reason, ident))
            else:
                old_link, new_link = _change_link(db, before, body, action, ctx, now)
                before["link"] = old_link
            db.execute("UPDATE pharmacy_problems SET updated_by=?,updated_at=?,version=version+1 WHERE problem_id=?",
                       (ctx.actor, now, ident))
        after = _get(db, patient, ident)
        if action in ("link", "unlink"):
            after["link"] = new_link
            audit(db, ctx.actor, "pharmacy.problem.link" if action == "link" else "pharmacy.problem.unlink",
                  ident, before, after)
        else:
            db.execute("INSERT INTO pharmacy_problem_revisions(problem_id,version,action,snapshot_json,created_at) "
                       "VALUES (?,?,?,?,?)", (ident, after["version"], action, json.dumps(after, ensure_ascii=False), now))
            audit(db, ctx.actor, f"pharmacy.problem.{action}", ident, before, after)
        return {"record": {"problem_id": ident, "version": after["version"]}}
