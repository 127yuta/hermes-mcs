"""公開済みの本人の部屋だけで投稿の版と薬への言及を確かめる。"""
from datetime import datetime
import json
import re

from clinical_dates import absolute_date
import clinical_medication_text
import clinical_scope
import drug_map
import drug_reconciliation
import drug_timeline
from extract_validation_vocab import _RX_ROUTES
from inference_dependency_loss import source_bindings
from mcs_util import positive
from site_time import JST

_POST_LIMIT = 25


def posts(view, projects, *, pairs=None, full=False, cfg=None):
    """Read a bounded set of (room, post) pairs, or the latest posts, on one verified snapshot."""
    if full and (pairs is None or len(pairs) != 1):
        raise ValueError("bad_request")
    if pairs is not None:
        if len(pairs) > _POST_LIMIT or any(not positive(pid) or not positive(mid) for pid, mid in pairs):
            raise ValueError("bad_request")
        clause = " AND (project_id,message_id) IN (SELECT json_extract(value,'$[0]'),json_extract(value,'$[1]') FROM json_each(?))"
        params = (json.dumps(list(pairs)),)
    else:
        clause, params = "", ()
    rows = list(view.db.execute(
        "SELECT project_id,message_id,posted_at_ts,content_hash,substr(body_text,1,180) AS text FROM messages "
        "WHERE project_id IN (SELECT value FROM json_each(?)) AND body_state='full' "
        "AND posted_at_ts IS NOT NULL AND content_hash IS NOT NULL" + clause +
        " ORDER BY posted_at_ts DESC,message_id DESC LIMIT ?", (json.dumps(projects), *params, _POST_LIMIT + 1)))
    keys = [(row["project_id"], row["message_id"]) for row in rows[:_POST_LIMIT]]
    bindings = source_bindings(view.db, keys)
    items = [{**dict(row), "binding": binding} for row, binding in zip(rows, bindings) if binding]
    if full and items:
        item = items[0]
        item["text"] = original(view, projects, item={**item, "post_id": item["message_id"]})["body_text"]
    partial = len(items) < (len(rows) if pairs is None else len(pairs))
    return {"state": "partial" if partial else "ok", "posts": items}


def _observed(item):
    """Only explicit completed changes to the patient's own current medication qualify."""
    med, change = item["mention"], item["change"]
    temporal = change["time_scope"]
    if temporal == "unknown" and med.get("validation_status") == "verified":
        temporal = med.get("valid_time")
    if (item["subject_bucket"] != "patient" or med.get("unverified") or med.get("negated")
            or med.get("name_state") in ("unknown", "ambiguous") or not drug_map.valid_text(med.get("name"))
            or temporal != "current" or change["polarity"] != "affirmed"
            or change["implementation"] != "performed_report"
            or change["action"] not in ("start", "stop", "change", "increase", "decrease")):
        return False
    return True


def _assertions(med):
    """Only the named medication's own verified assertion, never another fact or the whole post."""
    if med.get("validation_status") != "verified" or med.get("name_state") != "grounded":
        return
    for quote in med.get("evidence_quotes", ()):
        span = clinical_scope.source_assertion_span(quote, med["name"])
        if span:
            yield quote[span[0]:span[1]]


def _route_mentioned(med):
    """A verified route reference may block comparison. Never assign a route from a quote."""
    if med.get("route"):
        return True
    for assertion in _assertions(med):
        # A formulation in the product name is not an administration instruction.
        text = assertion.replace(med["name"], "")
        if any(clinical_medication_text.medication_attribute_supported("route", route, text) for route in _RX_ROUTES):
            return True
    return False


# An explicit single dose is distinct from a daily amount, a strength and a remaining count.
# Match only quantities directly following the named product. Retain their literal spelling.
_AMOUNT = r"[0-9０-９]+(?:[.．][0-9０-９]+)?\s*(?:錠|包|枚|カプセル|[mｍ][gｇlｌ]|[gｇ]|㎎)"
_COURSE = re.compile(
    rf"(?:[1１]回(?:量)?\s*(?P<dose>{_AMOUNT})\s*)?"
    r"(?:を?\s*(?P<days>[0-9０-９]+\s*日(?:分|間))\s*)?"
    r"(?:(?:で|を|に)?(?:開始|追加|変更|増量|減量)(?:しました|した|です)?)?[。．.]?\s*", re.I)
_QUANTITY = re.compile(rf"(?:[0-9０-９]+\s*(?:日|回)|{_AMOUNT})", re.I)


def _course_mention(med):
    """Compare a literal course, never turn a fact's untyped quantity into a dose."""
    if med["action"] == "stop" or med.get("days") or med.get("dose"):
        return med
    courses = set()
    for assertion in _assertions(med):
        suffix = assertion.partition(med["name"])[2]
        text = re.sub(r"^\s*(?:を|は|が|[:：])?\s*", "", suffix)
        if not _QUANTITY.match(text):
            continue
        match = _COURSE.fullmatch(text)
        if not match:
            return {**med, "course_unknown": True}
        dose, days = match.groups()
        if dose and (not re.search(r"[1-9１-９]", dose) or not clinical_medication_text.medication_attribute_supported(
                "dose", dose, assertion, surface=med["name"])):
            return {**med, "course_unknown": True}
        courses.add((dose, days))
    if len(courses) != 1:
        return {**med, "course_unknown": True} if courses else med
    dose, days = courses.pop()
    return {**med, "dose": dose, "days": days}


def _reason(med, matches, date):
    if not matches:
        return "not_listed" if med["action"] == "start" else "no_reference"
    if len(matches) > 1:
        return "ambiguous"
    match = matches[0]
    line = match["structured"]
    if line.get("unreadable_direction"):
        return "unreadable_direction"
    if line["mark"] != "period" or not line["start"] <= date <= line["end"]:
        return "period_unknown"
    if not line.get("route") and _route_mentioned(med):
        return "route_unknown"
    if match["comparison"]["reasons"]:
        return "surface"
    if med.get("route") and med["route"] != line["route"]:
        return "route"
    comparison = match["comparison"]
    strength_unknown = (match["match_basis"] == "textual_base_only" and
                        (comparison["observed"]["strength"] is None) != (comparison["reference"]["strength"] is None))
    if med["action"] == "stop":
        return "strength_unknown" if strength_unknown else "stop"
    if med.get("course_unknown"):
        return "details_unknown"
    if med.get("dose") and line.get("dose") and drug_map.fold(str(med["dose"])) != drug_map.fold(str(line["dose"])):
        return "dose"
    if med.get("days"):
        days = re.fullmatch(r"([0-9]{1,4})日(?:間|分)?", drug_map.fold(str(med["days"])))
        if not days or not line.get("days") or not int(days[1]):
            return "days_unknown"
        if int(days[1]) != line["days"]:
            return "days"
    if med.get("dose") and not line.get("dose"):
        return "details_unknown"
    if strength_unknown:
        return "strength_unknown"
    return None if med["action"] == "start" else "details_unknown"


def mentions(view, projects, *, cfg, since_day, lines):
    """Compare the latest page per personal room, leaving unavailable material visible as a gap."""
    since = int(datetime.fromisoformat(since_day).replace(tzinfo=JST).timestamp())
    dictionary, state = drug_map.active_dictionary(view.db, cfg)
    refs = drug_reconciliation.medicine_references(dictionary, lines)
    partial = False
    found = {}
    for project in projects:
        page = drug_timeline.timeline(view, project, since=since, limit=50, cfg=cfg, page_only=True)
        coverage = page["coverage"]
        partial |= bool(page["next_cursor"] or any(coverage.get(k) for k in (
            "incomplete_bodies", "incomplete_reply_roots", "no_current_extraction", "failed_fetch_jobs",
            "withdrawn_time_unknown")) or not coverage.get("history_complete"))
        for item in page["items"]:
            if not _observed(item) or item.get("source_kind") == "attachment_ocr":
                continue
            med, change = _course_mention(item["mention"]), item["change"]
            day = datetime.fromtimestamp(item["posted_at_ts"], JST).date().isoformat()
            event = absolute_date(change.get("event_time"))
            if event and event > day:
                partial = True
                continue
            matches = drug_reconciliation.compare_medicine(dictionary, med["name"], refs)
            # The posting date bounds retrieval only. Never pick a prescription period from it.
            if not event:
                reason = "time_unknown"
            else:
                live = [r for r in matches if r["structured"]["mark"] == "period"
                        and r["structured"]["start"] <= event <= r["structured"]["end"]]
                matches = live or matches
                reason = "before_issued" if event < since_day else _reason(med, matches, event)
            if not reason:
                continue
            codes = sorted({r["structured"]["drug_code"] for r in matches if r["structured"]["drug_code"]})
            key = (project, item["message_id"], reason, codes[0] if len(codes) == 1 else drug_map.fold(med["name"]))
            found[key] = {"project_id": project, "post_id": item["message_id"], "date": day,
                          **({"days": med["days"]} if med.get("days") else {}),
                          "artifact": item["source_artifact_id"], "name": med["name"], "dose": med.get("dose"),
                          "action": change["description"], "reason": reason, "event_day": event,
                          "dictionary": getattr(dictionary, "sha256", None),
                          "name_only": state != "active" or not codes or not any(
                              r["match_basis"] == "single_identity_candidate" for r in matches),
                          "matches": [m["structured"] for m in matches]}
    results = list(found.values())
    for offset in range(0, len(results), 64):
        batch = results[offset:offset + 64]
        bindings = source_bindings(view.db, [(r["project_id"], r["post_id"]) for r in batch])
        for row, binding in zip(batch, bindings):
            row["binding"] = binding
            partial |= not binding
    held_reasons = {"before_issued", "days_unknown", "time_unknown", "period_unknown", "ambiguous",
                    "no_reference", "details_unknown", "strength_unknown", "route_unknown", "unreadable_direction"}
    return {"state": "partial" if partial else "ok",
            "items": [r for r in results if r["binding"] and r["reason"] not in held_reasons],
            "held": [r for r in results if r["binding"] and r["reason"] in held_reasons]}


def original(view, projects, *, item, cfg=None):
    """Reopen only the exact occurrence compared, without following a cross-room post identifier."""
    from local_chat_view import review_posts

    project, message = item["project_id"], item["post_id"]
    if project not in projects or source_bindings(view.db, [(project, message)])[0] != item["binding"]:
        return None
    post = review_posts(view, set(projects), project, str(message))["items"][0]
    return {k: post[k] for k in ("project_id", "message_id", "posted_at_ts", "sender_name", "body_text")}
