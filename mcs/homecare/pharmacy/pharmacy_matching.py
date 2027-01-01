"""薬の言及と処方の候補。人が選んだ結果だけを既存の候補履歴に残す。"""
from __future__ import annotations

from datetime import date
import sqlite3

import homecare_links
import homecare_registry
import homecare_suggestions as suggestions
import homecare_visits
from homecare_records import InvalidFields, get, record_id, require_actor, unknown_fields
from homecare_store import Conflict, audit, transaction
from mcs_util import loads_dict, payload_hash, valid_hash
import inquiry_reply_view
import patient_post_matching as matching
import pharmacy_expected
import pharmacy_prescriptions as prescriptions
from pharmacy_staff import require_pharmacist

_OUTCOMES = {"ledger": "台帳が正しい", "changed": "処方が変わった", "other": "別の人・過去の話"}
_MEDICINE = "pharmacy.medication_mention"


def _publication(ctx, patient, reader, **options):
    read = getattr(ctx.care_events, "patient_read", None)
    if read is None:
        return None
    try:
        return read(patient, reader, **options)
    except (OSError, sqlite3.Error):
        return None


def _course(db, patient):
    """Keep every source with an overlapping course. The most recent issue is the lower bound."""
    today = homecare_visits.site_today()
    headers = [dict(row) for row in prescriptions.history_headers(db, patient) if row["issued_on"] <= today]
    if not headers:
        return [], []
    day = headers[-1]["issued_on"]
    by_id = {h["prescription_id"]: h for h in headers}
    instructions = pharmacy_expected.instructions_by_prescription(db, patient, through=day)
    lines = []
    for row in db.execute(
            "SELECT l.prescription_id,l.position,l.rp_no,l.drug_name AS name,l.dose,l.drug_code,l.code_system,l.route,"
            "l.line_kind,l.started_on,l.ended_on,l.days,l.direction,l.interval_days,l.timings,l.usage,l.usage_read,l.per_day "
            "FROM pharmacy_prescription_lines l JOIN pharmacy_prescriptions p USING(prescription_id) "
            f"WHERE p.patient_id=? AND p.{prescriptions.EFFECTIVE} AND p.issued_on<=? "
            "ORDER BY p.issued_on DESC,l.prescription_id DESC,l.position", (patient, day)):
        line = pharmacy_expected.read_period_line(row)
        header = by_id[line["prescription_id"]]
        scheduled = pharmacy_expected.scheduled_line(line, instructions.get(line["prescription_id"]))
        period, boundary = pharmacy_expected.course_bounds(scheduled, header["issued_on"])
        if boundary and boundary.isoformat() < day:
            continue
        if header["issued_on"] < day and period["mark"] == "point":
            continue
        for field in ("direction", "rp_no", "timings", "usage", "usage_read", "per_day"):
            line.pop(field)
        end = period.get("end") or period.get("recorded_end")
        lines.append({**line, "start": period.get("start"), "end": end.isoformat() if end else None, "mark": period["mark"],
                      "institution": header["institution"], "issued_on": header["issued_on"],
                      "version": header["version"]})
    return headers, lines


def _decisions(db, patient):
    decisions, previous = {}, {}
    for key, reason, raw in db.execute(
            "SELECT dedupe_key,decision_reason,evidence_json FROM suggestions WHERE patient_id=? AND status='adopted' "
            "AND mechanism='pharmacy.matching' AND kind=? ORDER BY suggestion_id", (patient, _MEDICINE)):
        decisions[key] = reason
        basis = loads_dict(raw) or {}
        previous[basis.get("project_id"), basis.get("post_id"), basis.get("medicine")] = basis
    return decisions, previous


def _medications(db, patient, ctx):
    headers, lines = _course(db, patient)
    if not headers:
        return {"state": "no_prescription", "items": []}
    latest = headers[-1]
    result = _publication(ctx, patient, matching.mentions, since_day=latest["issued_on"], lines=lines)
    if result is None:
        return {"state": "missing", "items": []}
    decisions, previous = _decisions(db, patient)
    revision = payload_hash([headers, homecare_links.history_heads(db, patient_id=patient).get(patient)])
    for item in (*result["items"], *result.get("held", ())):
        item["revision"] = revision
        item["key"] = payload_hash([patient, item])
        item["decision"] = decisions.get(item["key"])
        old = previous.get((item["project_id"], item["post_id"], payload_hash(item["name"])))
        if old and not item["decision"]:
            item["recheck"] = "source" if any(old.get(k) != item[k] for k in ("binding", "artifact")) else "prescription"
    result["latest"] = latest
    return result


def _read(db, params, ctx):
    patient = record_id(params.get("patient"))
    get(db, "patient", patient)
    if "inquiry" in params:
        inquiry, version = record_id(params["inquiry"]), record_id(params.get("version"))
        actor = (ctx.actor_context or {}).get("staff_id")
        if params.get("saved") == "1":
            return {"patient_id": patient, "inquiry_id": inquiry, "version": version,
                    **_inquiry_posts(db, patient, inquiry, version, actor, ctx, saved=True)}
        result = _inquiry_posts(db, patient, inquiry, version, actor, ctx)
        if "key" in params:
            item = _selected(result, params["key"])
            return {"patient_id": patient, "inquiry_id": inquiry, "item": item}
        return {"patient_id": patient, "inquiry_id": inquiry, "version": version, **result}
    result = _medications(db, patient, ctx)
    if "key" in params:
        item = _selected(result, params["key"], include_held=True)
        return {"patient_id": patient, "key": item["key"], "original": _original(ctx, patient, item)}
    return {"patient_id": patient, **result}


def _original(ctx, patient, item):
    post = _publication(ctx, patient, matching.original, item=item)
    if post is None:
        raise Conflict("version_conflict")
    return post


def _selected(result, key, *, include_held=False):
    for item in (*result["items"], *(result.get("held", ()) if include_held else ())):
        if item["key"] == key:
            return item
    raise Conflict("version_conflict")


def _save_choice(db, patient, actor, kind, key, evidence, outcome, record):
    choice = suggestions.propose_tx(db, kind, patient, {}, evidence, key, mechanism="pharmacy.matching", actor=actor)
    if choice["reused"]:
        raise Conflict("version_conflict")
    ident = choice["record"]["suggestion_id"]
    suggestions.decide_tx(db, ident, "adopted", expected_version=1, actor=actor, reason=outcome, adopted_record=record)
    audit(db, actor, "pharmacy.matching.review", ident, None, {**record, "outcome": outcome})


def _review(db, body, op, ctx):
    if unknown_fields(body, ("actor", "patient_id", "key", "outcome")) or not valid_hash(body.get("key")):
        raise InvalidFields(["values"])
    patient, outcome = record_id(body.get("patient_id")), body.get("outcome")
    if not isinstance(outcome, str) or outcome not in _OUTCOMES:
        raise InvalidFields(["outcome"])
    with transaction(db):
        require_pharmacist(db, ctx.actor, ctx.registry)
        if ctx.staff_id is not None and ctx.actor != ctx.staff_id:
            raise ValueError("auth_required")
        result = _medications(db, patient, ctx)
        item = _selected(result, body["key"])
        basis = {key: item[key] for key in ("project_id", "post_id", "binding", "artifact", "revision", "reason")}
        basis["medicine"] = payload_hash(item["name"])
        basis["prescription_id"] = result["latest"]["prescription_id"]
        basis["version"] = result["latest"]["version"]
        record = {"patient_id": patient, "key": item["key"], "outcome": outcome}
        _save_choice(db, patient, ctx.actor, _MEDICINE, item["key"], basis, outcome, record)
        return {"record": record}


def _origins(db, patient):
    """One current origin per inquiry. A phone answer must not redirect a later reply to a second inquiry."""
    rows = db.execute(
        "WITH latest AS (SELECT json_extract(evidence_json,'$.inquiry_id') AS id,max(suggestion_id) AS sid "
        "FROM suggestions WHERE patient_id=? AND kind='pharmacy.inquiry_link' AND status='adopted' "
        "AND mechanism='pharmacy.matching' GROUP BY id) "
        "SELECT i.inquiry_id,i.version,i.sent_by,i.status,i.answered_at,i.sent_at,i.target_drug,i.to_whom,s.suggestion_id,"
        "json_extract(s.evidence_json,'$.origin') AS origin,json_extract(s.evidence_json,'$.project_id') AS project_id,"
        "json_extract(s.evidence_json,'$.post_id') AS post_id FROM latest "
        "JOIN suggestions s ON s.suggestion_id=latest.sid JOIN pharmacy_inquiries i ON i.inquiry_id=latest.id "
        "WHERE i.patient_id=? AND i.channel='ict' AND i.sent_at IS NOT NULL", (patient, patient))
    return {r["inquiry_id"]: dict(r) for r in rows}


def _inquiry_links(db, patient, inquiry):
    links = _origins(db, patient)
    own = links.pop(inquiry, None)
    if not own:
        return None, None, []
    others = [r for r in links.values() if r["project_id"] == own["project_id"]]
    return own["suggestion_id"], own["origin"], others


def _reply_counts(view, projects, *, cfg, eligible, origins, history):
    counts = {}
    for key in eligible:
        row = origins[key]
        others = [other for other in origins.values()
                  if other["inquiry_id"] != key and other["project_id"] == row["project_id"]]
        data = inquiry_reply_view.inquiry_posts(view, projects, cfg=cfg, inquiry={**row, "link_version": history},
                                                link=row["origin"], others=others)
        if data is not None:
            answers = [item for item in data["items"] if item["kind"] == "answer"]
            counts[key] = dict(state=data["state"], count=len(answers), revision=payload_hash(answers))
    return counts


def reply_counts(db, patient, actor, requested, ctx):
    """One publication per patient. Inspect each explicitly linked, still unanswered inquiry only once."""
    if not requested:
        return {}
    require_actor(db, actor)
    team = db.execute("SELECT 1 FROM care_team WHERE patient_id=? AND staff_id=? AND ended_at IS NULL LIMIT 1",
                      (patient, actor)).fetchone()
    origins = _origins(db, patient)
    eligible = [key for key, row in origins.items() if requested.get(key) == row["version"]
                and row["status"] == "sent" and not row["answered_at"] and (row["sent_by"] == actor or team)]
    if not eligible:
        return {}
    history = homecare_links.history_heads(db, patient_id=patient).get(patient)
    return _publication(ctx, patient, _reply_counts, eligible=eligible, origins=origins, history=history) or {}


def _saved_source(db, patient, inquiry):
    stored = db.execute(
        "SELECT evidence_json FROM suggestions WHERE patient_id=? AND kind='pharmacy.inquiry_reply' "
        "AND status='adopted' AND mechanism='pharmacy.matching' AND json_extract(evidence_json,'$.inquiry_id')=? "
        "ORDER BY suggestion_id DESC LIMIT 1", (patient, inquiry)).fetchone()
    return loads_dict(stored[0]) if stored else None


def _saved_reply(result, source):
    if not result or not result.get("origin") or result["origin"]["key"] != source["origin"]:
        return {"state": "changed"}
    for item in result["items"]:
        if item["kind"] == "answer" and all(item[k] == source[k] for k in ("project_id", "post_id", "binding", "artifact")):
            return {"state": "ok", "item": item}
    return {"state": "changed"}


def _inquiry_posts(db, patient, inquiry, version, actor, ctx, *, saved=False):
    """Reject another patient's id, a different sender or team, and a concurrent manual answer."""
    require_actor(db, actor)
    row = db.execute(
        "SELECT inquiry_id,version,sent_at,sent_by,target_drug,to_whom,status,answered_at FROM pharmacy_inquiries "
        "WHERE patient_id=? AND inquiry_id=? AND version=? AND channel='ict'",
        (patient, inquiry, version)).fetchone()
    if row is None or bool(row["answered_at"]) != saved or (not saved and row["status"] != "sent"):
        raise Conflict("version_conflict")
    assignment = db.execute("SELECT max(assignment_id) FROM care_team WHERE patient_id=? AND staff_id=? "
                            "AND ended_at IS NULL", (patient, actor)).fetchone()[0]
    if row["sent_by"] != actor and not assignment:
        raise ValueError("project_not_allowed")
    if saved:
        source = _saved_source(db, patient, inquiry)
        if not source:
            return {"state": "manual"}
        # Resolution or withdrawal adds one transition. Any other new version corrected the recorded answer.
        if version != source["version"] + 1 + int(row["status"] != "sent"):
            return {"state": "changed"}
        version = source["version"]
    history = homecare_links.history_heads(db, patient_id=patient).get(patient)
    link_id, link, others = _inquiry_links(db, patient, inquiry)
    result = _publication(ctx, patient, inquiry_reply_view.inquiry_posts,
                          inquiry={**dict(row), "version": version, "link_version": history}, link=link, others=others)
    if saved:
        return _saved_reply(result, source)
    if not result:
        return {"state": "missing", "items": [], "choices": []}
    revision = [patient, actor, assignment, inquiry, version, history, link_id]
    for choice in result["choices"]:
        choice["selection"] = payload_hash([revision, choice["key"]])
    for item in result["items"]:
        item["key"] = payload_hash([revision, link, item])
    result["answer_count"] = sum(item["kind"] == "answer" for item in result["items"])
    result["days"] = (date.fromisoformat(homecare_visits.site_today()) - date.fromisoformat(row["sent_at"][:10])).days
    return result


def _link(db, body, op, ctx):
    if unknown_fields(body, ("patient_id", "actor", "id", "expected_version", "selection")):
        raise InvalidFields(["values"])
    patient, inquiry = record_id(body.get("patient_id")), record_id(body.get("id"))
    with transaction(db):
        if ctx.actor != ctx.staff_id:
            raise ValueError("auth_required")
        result = _inquiry_posts(db, patient, inquiry, record_id(body.get("expected_version")), ctx.staff_id, ctx)
        choice = next((row for row in result["choices"] if row["selection"] == body.get("selection")), None)
        if not choice or choice == result.get("origin"):
            raise Conflict("version_conflict")
        evidence = {"inquiry_id": inquiry, "origin": choice["key"],
                    **{field: choice[field] for field in ("project_id", "post_id", "binding")}}
        record = {"patient_id": patient, "inquiry_id": inquiry, "selection": choice["selection"]}
        _save_choice(db, patient, ctx.actor, "pharmacy.inquiry_link", choice["selection"], evidence, "linked", record)
        return {"record": record}


def verified_answer(db, fields, ctx):
    """Called inside inquiry.answer's transaction. Only a completed save retains the source reference."""
    if not db.in_transaction:
        raise RuntimeError("reply outside transaction")
    if ctx.actor != ctx.staff_id:
        raise ValueError("auth_required")
    evidence = fields["reply_evidence"]
    if not isinstance(evidence, dict) or set(evidence) != {"patient_id", "key"} or not valid_hash(evidence.get("key")):
        raise InvalidFields(["reply_evidence"])
    patient, inquiry = record_id(evidence["patient_id"]), record_id(fields.get("id"))
    homecare_links.require_patient_scope(db, patient, ctx.allowed)
    version = record_id(fields.get("expected_version"))
    result = _inquiry_posts(db, patient, inquiry, version, ctx.staff_id, ctx)
    item = _selected(result, evidence["key"])
    if item["kind"] != "answer" or any(fields.get(k) != item[k] for k in ("answered_at", "answer_source")):
        raise Conflict("version_conflict")
    source = {key: item[key] for key in ("project_id", "post_id", "binding", "artifact")}
    source.update(inquiry_id=inquiry, version=version, origin=result["origin"]["key"], origin_post_id=result["origin"]["post_id"])
    _save_choice(db, patient, ctx.actor, "pharmacy.inquiry_reply", item["key"], source, "answered",
                 {"patient_id": patient, "inquiry_id": inquiry, "version": version + 1})
    return {k: v for k, v in fields.items() if k != "reply_evidence"}


READS = {"matching": homecare_registry.read(_read, subject="patient")}
WRITES = {
    "matching.review": homecare_registry.write(_review, level="clinical_confirm"),
    "matching.link": homecare_registry.write(_link, level="nonclinical_write",
        row_refs=(("id", "pharmacy_inquiries", "inquiry_id", False),)),
}
