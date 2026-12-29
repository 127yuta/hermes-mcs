"""Compare explicit phone links, registered answers and human checks. Never turn a reply into a physical observation."""
import sqlite3

import homecare_carryovers
import homecare_contact_topics
import homecare_records as records
from homecare_store import Conflict
from mcs_util import payload_hash
import pharmacy_matching


def candidates(db, visit, questions, ctx):
    """Only unadopted candidates. No candidate can close a task or become an answer on its own."""
    replies = [row["reply"] for row in questions.values() if row.get("reply")]
    requested = {r["inquiry_id"]: r["inquiry_version"] for r in replies
                 if r["channel"] == "ict" and r["status"] == "sent" and not r["answered_at"]}
    try:
        found = pharmacy_matching.reply_counts(db, visit["patient_id"], visit["staff_id"], requested, ctx)
    except (sqlite3.OperationalError, OSError):
        found = {}
    for reply in replies:
        if reply["inquiry_id"] in requested:
            reply["candidates"] = found.get(reply["inquiry_id"], {"state": "missing"})


def phone_answers(db, patient, questions, missing):
    ids = {int(row["id"]) for row in questions.values() if row["source"] == "carryover"}
    try:
        return homecare_contact_topics.carryover_answers(db, patient, ids)
    except (sqlite3.OperationalError, OSError):
        missing.append("phone")
        return {}


def attach(row, phones, missing):
    if row["source"] != "carryover":
        return
    row["phone_unavailable"] = "phone" in missing
    phone = phones.get(int(row["id"]))
    if not phone:
        return
    if not phone["valid"]:
        row["phone"] = {"valid": False, "contact_id": phone["contact_id"]}
        return
    row["phone"] = {key: phone[key] for key in ("valid", "confirmed", "recipient_name", "contacted_at", "actor",
                                               "result", "memo", "answer_kind", "contact_id", "thread_id")}
    # A general telephone reply cannot identify one of several medication uses, or stand in for an examination.
    row["answered"] = bool(phone["confirmed"] and row["methods"] == ["remote"] and not row.get("reviews")
                           and not row["recheck"] and row["order"] == "earlier")


def siblings(row, peers):
    return (item for item in peers.values() if item["source"] == "carryover" and item["id"] == row["id"])


def offer_completion(questions, proofs, missing):
    """Two independently checked visits can first become ordered after both actual times arrive."""
    if {"phone", "methods", "outcome"} & set(missing):
        return
    groups = {}
    for row in questions.values():
        if row.get("multiple"):
            groups.setdefault(row["id"], []).append(row)
    for group in groups.values():
        if len(group) > 1 and all(row["order"] == "earlier" and row["key"] in proofs and _ready(row)
                                  for row in group):
            target = next((r for r in group if "previous_day" not in r), group[0])
            members = [(r["revision"], proofs[r["key"]]) for r in group]
            target.update(can_complete=True, check_id=proofs[target["key"]],
                          revision=payload_hash([target["revision"], members]))


def _ready(row):
    return not (row.get("stale") or row.get("phone_unavailable") or "undecided" in row["methods"]
                or row.get("status") in ("future", "planned", "stale"))


def _handover(db, visit, row, action, note, peers):
    """Reuse the open handover. Its final mark covers all scopes, never the first of several uses."""
    actor = visit["staff_id"]
    checked = action in ("checked", "complete")
    if row["source"] != "carryover":
        previous = row.get("carryover_id")
        if previous or checked:
            return previous, None
        return homecare_carryovers.add(db, visit["visit_id"], {
            "body": note, "expected_visit_version": visit["version"]}, actor=actor)["carryover_id"], None
    key = int(row["id"])
    if row["order"] != "earlier":
        raise records.InvalidFields(["visit"])
    if checked and row.get("multiple") and any(
            other["key"] != row["key"] and other.get("action") != "checked" for other in siblings(row, peers)):
        return key, None
    if checked or not row["carried_here"]:
        mark = homecare_carryovers.mark(db, key, visit["visit_id"], {
            "action": "checked" if checked else "carried", "expected_source_version": row["from_version"],
            "expected_visit_version": visit["version"], "expected_version": row["mark_version"], "note": note}, actor=actor)
        if checked and row.get("multiple"):
            return key, mark["mark_id"]
    return key, None


def decide(db, visit, row, values, peers):
    """Write the answer and the existing handover in the caller's transaction."""
    action = values.get("action")
    if action not in ("checked", "missed", "other", "reopen", "complete") or records.unknown_fields(values, ("action", "note")):
        raise records.InvalidFields(["action"])
    if action == "complete" and not row.get("can_complete"):
        raise Conflict("version_conflict")
    if (row.get("action") == "checked") != (action in ("reopen", "complete")):
        raise Conflict("version_conflict")
    if action == "checked" and not _ready(row):
        raise records.InvalidFields(["methods"])
    bad = []
    note = records.text_field(values, bad, "note", 200, required=True)
    if bad:
        raise records.InvalidFields(bad)
    ident, mark_id = ((row.get("carryover_id"), None) if action == "reopen" else
                      _handover(db, visit, row, action, note, peers))
    return dict(action=action, methods=row["methods"], reason=row["reason"], note=note,
                completed=row["methods"] if action == "checked" else [], carryover_id=ident), mark_id
