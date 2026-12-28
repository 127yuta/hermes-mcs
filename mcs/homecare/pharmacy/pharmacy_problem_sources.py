"""薬学的課題の根拠を患者と版で再照合する。原文と処方の行は転記しない。"""
from __future__ import annotations

from datetime import datetime

import homecare_records as records
from homecare_store import Conflict, in_values
from homecare_visits import SITE_TIME, visit
import pharmacy_prescriptions
import pharmacy_records_reports

PAGE = 25
# Each projection exposes the same reference fields. Only a prescription has a selectable line.
# The visit version participates in the version of any source whose date is derived from that visit.
_LOCAL = {
    "visit": (
        "visits v", "v.visit_id", "v", "v.status='done'", "v.version",
        "v.visit_date||COALESCE('T'||v.actual_start_time,'')", "v.note", "v.purpose_note", "''"),
    "record": (
        "pharmacy_visit_records r JOIN visits v ON v.visit_id=r.visit_id AND v.patient_id=r.patient_id",
        "r.record_id", "r", "r.status='confirmed' AND v.status='done'", "r.version||':'||v.version",
        "v.visit_date||COALESCE('T'||v.actual_start_time,'')", "r.condition_change", "r.guidance", "''"),
    "prescription": (
        "pharmacy_prescriptions p JOIN pharmacy_prescription_lines l USING(prescription_id)",
        "p.prescription_id", "p", "p.voided_at IS NULL", "p.version",
        "p.issued_on", "l.drug_name", "p.institution", "''"),
    "inquiry": (
        "pharmacy_inquiries i", "i.inquiry_id", "i", "i.sent_at IS NOT NULL AND i.status!='withdrawn'",
        "i.version", "i.sent_at", "i.rationale", "i.content", "i.answer"),
    "carryover": (
        "visit_carryovers c JOIN visits v ON v.visit_id=c.from_visit_id AND v.patient_id=c.patient_id "
        "LEFT JOIN visit_carryover_results m ON m.mark_id=(SELECT MAX(mark_id) FROM visit_carryover_marks "
        "WHERE carryover_id=c.carryover_id)",
        "c.carryover_id", "c", "v.status!='cancelled' AND COALESCE(m.action,'')!='withdrawn'",
        "v.version||':'||COALESCE(m.mark_version,0)", "v.visit_date", "c.body", "COALESCE(m.note,'')",
        "CASE WHEN m.action='checked' THEN '確認済み' ELSE '未解決' END"),
}
KINDS = (*_LOCAL, "post")


def _time(stamp):
    return datetime.fromtimestamp(stamp, SITE_TIME).isoformat(timespec="seconds")[:19] if stamp is not None else ""


def _local(db, patient, kind, refs, offset):
    table, key, alias, valid, version, occurred, situation, action, result = _LOCAL[kind]
    row = "l.position" if kind == "prescription" else "0"
    clause, args = "", ()
    if refs is not None:
        marks, args = in_values({ref["source_id"] for ref in refs})
        clause = f" AND {key} IN ({marks})"
    limit = " LIMIT ? OFFSET ?" if refs is None else ""
    if limit:
        args = (*args, PAGE + 1, offset)
    rows = db.execute(
        f"SELECT {key} AS source_id,{row} AS row_key,CAST({version} AS TEXT) AS source_version,"
        f"{occurred} AS occurred,{alias}.created_at AS stamp,{situation} AS situation,{action} AS action,"
        f"{result} AS result FROM {table} WHERE {alias}.patient_id=? AND {valid}{clause} "
        f"ORDER BY occurred DESC,source_id DESC,row_key{limit}", (patient, *args))
    items = []
    for row in rows:
        item = dict(row, kind=kind)
        item["recorded"] = _time(item.pop("stamp"))
        items.append(item)
    return items


def _posts(patient, reader, refs, *, full=False):
    if not reader or not hasattr(reader, "patient_posts"):
        return [], "missing"
    pairs = [(ref["row_key"], ref["source_id"]) for ref in refs] if refs is not None else None
    found = reader.patient_posts(patient, pairs, full=True) if full else reader.patient_posts(patient, pairs)
    # A posting time says nothing about when the reported observation took place.
    return [{"kind": "post", "source_id": post["message_id"], "row_key": post["project_id"],
             "source_version": post["binding"] + ":" + post["content_hash"],
             "recorded": _time(post["posted_at_ts"]), "occurred": "", "situation": post["text"],
             "action": "", "result": ""} for post in found["posts"]], found["state"]


def _key(row):
    return row["kind"], row["source_id"], row["row_key"]


def resolve(db, patient, reader, links, *, full=False):
    """Bounded by source kinds, not by links. Stale or invisible targets contribute no source fields."""
    current = {}
    for kind in KINDS:
        refs = [item for item in links if item["kind"] == kind]
        if refs:
            rows = _posts(patient, reader, refs, full=full)[0] if kind == "post" else _local(db, patient, kind, refs, 0)
            current.update((_key(row), row) for row in rows)
    resolved = []
    for link in links:
        row = current.get(_key(link))
        if row and row["source_version"] == link["source_version"]:
            resolved.append((row, None))
        elif row and link["kind"] != "post":
            # Only a visible, still eligible ledger row may explain a change. Never expose a post binding,
            # a previous quote, or even a version of a cancelled, missing or out-of-scope record.
            resolved.append((None, {"linked": link["source_version"], "current": row["source_version"]}))
        else:
            resolved.append((None, None))
    return resolved


def checked(db, patient, reader, ref, *, full=False):
    if not isinstance(ref, dict) or ref.get("kind") not in KINDS or not isinstance(ref.get("source_version"), str):
        raise records.InvalidFields(["source"])
    if type(ref.get("source_id")) is not int:
        raise records.InvalidFields(["source_id"])
    records.record_id(ref["source_id"])
    if type(ref.get("row_key")) is not int or not 0 <= ref["row_key"] < 2**63:
        raise records.InvalidFields(["row_key"])
    (source, _change), = resolve(db, patient, reader, [ref], full=full)
    if source is None:
        raise Conflict("version_conflict")
    return _original(db, patient, source) if full else source


def _original(db, patient, source):
    ident = source["source_id"]
    if source["kind"] == "visit":
        source["original"] = visit(db, ident)
    elif source["kind"] == "record":
        source["original"], = pharmacy_records_reports.of_patient(db, patient, record_id=ident)
    elif source["kind"] == "prescription":
        # Match the stored position, even when two lines have the same name and day.
        rx = pharmacy_prescriptions.courses_by_id(db, [ident], positions=True).get(ident)
        if (not rx or rx["patient_id"] != patient or rx["voided_at"] is not None
                or str(rx["version"]) != source["source_version"]
                or not any(line["position"] == source["row_key"] for line in rx["lines"])):
            raise Conflict("version_conflict")
        source["original"] = rx
    elif source["kind"] == "inquiry" and db.execute(
            "SELECT 1 FROM pharmacy_inquiries WHERE patient_id=? AND inquiry_id=? AND version=? AND kind='proposal'",
            (patient, ident, source["source_version"])).fetchone():
        source["proposal_id"] = ident
    return source


def preview(db, patient, reader, params):
    """One candidate selected for review. Its version travels in the response and the subsequent write only."""
    kind = params.get("kind")
    if kind not in KINDS:
        raise ValueError("bad_request")
    ref = {"kind": kind, "source_id": records.record_id(params.get("source_id")),
           "row_key": records.record_id(params.get("row_key")) if kind in ("post", "prescription") else 0}
    rows = _posts(patient, reader, [ref], full=True)[0] if kind == "post" else _local(db, patient, kind, [ref], 0)
    for row in rows:
        if _key(row) == _key(ref):
            return _original(db, patient, row)
    raise ValueError("not_found")


def outstanding(db, patient, problem_id):
    """Only links still matching the current version count as outstanding handover notes."""
    table, key, alias, valid, version, *_ = _LOCAL["carryover"]
    row = db.execute(
        f"SELECT COUNT(*) OVER (),c.body FROM {table} JOIN pharmacy_problem_links ref ON ref.source_id={key} "
        f"WHERE {alias}.patient_id=? AND ref.problem_id=? AND ref.kind='carryover' AND ref.removed_at IS NULL "
        f"AND {valid} AND COALESCE(m.action,'')!='checked' AND ref.source_version=({version}) "
        "ORDER BY c.carryover_id LIMIT 1", (patient, problem_id)).fetchone()
    return {"outstanding": row[0] if row else 0, "next_check": row[1] if row else None}


def candidates(db, patient, reader, params):
    kind = params.get("kind")
    if kind not in KINDS:
        raise ValueError("bad_request")
    offset = records.page_offset(params)
    if kind == "post":
        if offset:
            raise ValueError("bad_request")
        items, state = _posts(patient, reader, None)
    else:
        items, state = _local(db, patient, kind, None, offset), "ok"
    return {"items": items[:PAGE], "more": len(items) > PAGE, "state": state}
