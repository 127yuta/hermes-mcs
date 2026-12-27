"""Resolve open visit questions from the original, already authorized sources. No inferred matches."""
import json
import sqlite3

import homecare_carryovers
from mcs_util import payload_hash
import pharmacy_home_observations
import pharmacy_outcomes
import pharmacy_state_review
from pharmacy_usage import TIMING_WORDS

METHODS = ("physical", "self", "present", "remote", "undecided")


def _question(kind, ident, version, title, text, day, *, scope=None, physical=False, **extra):
    # Use only stable references, never an abbreviation, display order, drug name or patient name.
    methods = ["physical"] if physical else ["undecided"]
    key = payload_hash([kind, ident, version, scope, methods])
    return dict(key=key, source=kind, id=str(ident), source_version=str(version), title=title, text=text,
                day=day or "", methods=methods, physical=physical, scope=scope, **extra)


def carryover_version(origin, target, mark, version, order, recheck):
    """The visit list and the individual questions must agree on current handover evidence."""
    return payload_hash([origin, target, mark, version, order, bool(recheck)])


def _carryovers(db, patient, visit):
    rows = homecare_carryovers.for_patient(db, patient, target_id=visit["visit_id"])
    # A corrected contributor invalidates the final mark, but not another visit's valid scope.
    # Keep the reset for old closures whose contributing checks were never recorded.
    rechecks = [m["mark_id"] for r in rows if r["state"] == "open" for m in r["marks"]
                if m["recheck"] and m["action"] == "checked"]
    traced = {r[0] for r in db.execute(
        "SELECT DISTINCT mark_id FROM pharmacy_onsite_mark_checks WHERE mark_id IN (SELECT value FROM json_each(?))",
        (json.dumps(rechecks),))} if rechecks else set()
    for row in rows:
        if row["state"] != "open" or row["order"] == "exclude" or row["from_visit_status"] == "cancelled":
            continue
        marks = row["marks"]
        last = marks[-1]["mark_id"] if marks else 0
        carried = next((mark for mark in reversed(marks) if mark["visit_id"] == visit["visit_id"]
                        and not mark["recheck"] and mark["action"] == "carried"), None)
        version = carryover_version(row["from_visit_version"], row["target_version"], last, row["version"],
                                    row["order"], row["recheck"])
        question = _question("carryover", row["carryover_id"], version, row["body"], row["body"],
                        row["from_visit_date"], origin=row["from_visit_id"], actor_name=row["actor_name"],
                        order=row["order"], order_reason=row["order_reason"], mark_version=row["version"],
                        from_version=row["from_visit_version"], carried_here=bool(carried),
                        carried_note=carried["note"] if carried else "",
                        latest_mark=last, recheck=bool(row.get("recheck")))
        if carried and carried["mark_id"] == last and carried["visit_version"] == visit["version"]:
            prior = marks[-2] if len(marks) > 1 else {}
            old = carryover_version(row["from_visit_version"], row["target_version"], prior.get("mark_id", 0),
                                    row["version"] - 1, row["order"], prior.get("recheck"))
            question["prior_key"] = _question("carryover", row["carryover_id"], old, "", "", "")["key"]
        question["_recheck_id"] = next((m["mark_id"] for m in reversed(marks) if m["recheck"]
                                        and m["mark_id"] not in traced and m["action"] != "carried"), 0)
        yield question


def _observations(observations, day):
    for row in observations:
        if not pharmacy_home_observations.needs_review(row, day):
            continue
        moved = row["recorded_visit_date"] != row["visit_date"]
        when = TIMING_WORDS.get(row["timing"], "頓用" if row["timing"] == "prn" else "時点未確認")
        for target in row["targets"] or [None]:
            scope = {k: row[k] for k in ("place", "place_kind", "starts_on", "ends_on", "timing")}
            if moved:
                # A check made before the change cannot close this review.
                scope["visit_version"] = row["current_visit_version"]
            scope["target"] = {key: target.get(key) for key in (
                "digest", "prescription_id", "prescription_version", "position", "item_key", "item_version")} if target else None
            label = "　".join(filter(None, (row["place"], when, target and target["drug_name"])))
            yield _question("observation", row["observation_id"], row["version"], label, row["note"],
                            row["observed_at"], scope=scope, physical=True, actor_name=row["actor_name"],
                            origin=row["visit_id"], origin_day=row["recorded_visit_date"], stale=row["stale"],
                            current_visit_day=row["visit_date"], current_visit_version=row["current_visit_version"],
                            reported_by=row["source"], result=row["result"])


def _review_events(db, patient, carryovers, ctx, *, dated):
    params = {"patient": patient, "planned": "previsit" if dated else "1"}
    if carryovers:
        params["carryovers"] = ",".join(map(str, carryovers))
    offset = 0
    while True:
        page = pharmacy_outcomes.read(db, {**params, "offset": offset}, ctx)
        for proposal in page["items"]:
            if proposal.get("status") == "rejected":
                continue
            for event in proposal["history"]:
                if not event["replaced_by"]:
                    yield proposal, event
        if not page["more"]:
            return
        offset += len(page["items"])


def _reviews(db, patient, day, carryovers, ctx):
    for proposal, event in _review_events(db, patient, carryovers, ctx, dated=True):
        reply = {key: proposal.get(key) for key in ("inquiry_id", "inquiry_version", "channel", "status",
                                                    "answered_at", "answer", "answer_source")}
        linked = carryovers.get(str(event["carryover_id"]))
        if event["stale"]:
            if linked and reply["answered_at"]:
                linked.setdefault("older_answers", {})[str(reply["inquiry_id"])] = reply
            continue
        if linked is not None:
            # The same handover, reached through a second route, is still one question.
            linked.setdefault("reviews", []).append({"reply": reply, **{
                k: event[k] for k in ("inquiry_id", "outcome_id", "version", "prescription_id", "position",
                                      "kind", "use_id", "review_on", "drug_name", "evidence")}})
        elif event["review_on"] and event["review_on"] <= day:
            scope = {k: event[k] for k in ("inquiry_id", "inquiry_version", "prescription_id",
                                           "position", "use_id", "review_on")}
            if event["kind"] == "use":
                scope["use_id"] = event["outcome_id"]
            yield _question("outcome", event["outcome_id"], event["version"],
                            event["drug_name"] or proposal["target_drug"] or "提案後の再評価",
                            event["evidence"], event["review_on"], scope=scope, actor_name=event["evaluator"], reply=reply)


def _scope(event):
    use = event["outcome_id"] if event["kind"] == "use" else event["use_id"]
    return event["inquiry_id"], event["prescription_id"], event["position"], use, event["review_on"]


def _group_reviews(row):
    groups = {}
    for event in row.get("reviews", []):
        groups.setdefault(_scope(event), []).append(event)
    return groups


def carryover_scopes(db, patient, keys):
    """A generic check cannot cover independent scopes. Never expose a disabled module's evidence."""
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='pharmacy_intervention_outcomes'").fetchone():
        return set()
    grouped = {}
    try:
        for _, event in _review_events(db, patient, keys, None, dated=False):
            key = event["carryover_id"]
            if key in keys and not event["stale"]:
                grouped.setdefault(key, set()).add(_scope(event))
    except (sqlite3.OperationalError, OSError):
        return keys
    return {key for key, scopes in grouped.items() if len(scopes) > 1}


def _edition_key(key, scope, evidence):
    return payload_hash([key, scope, [(e["outcome_id"], e["version"]) for e in evidence]])


def _single_key(row, visit_version):
    """Rebuild only the target visit's edition. Every other part of the evidence must still match."""
    version = carryover_version(row["from_version"], visit_version, row["latest_mark"], row["mark_version"],
                                row["order"], row["recheck"])
    key = _question("carryover", int(row["id"]), version, "", "", "")["key"]
    if not row.get("reviews"):
        return key
    return _edition_key(key, _scope(row["reviews"][0]), row["reviews"])


def task_decisions(questions, selected, visit):
    """A task-only revision changes a single handover key. The latest matching choice takes precedence."""
    by_source = {}
    for row in questions.values():
        if row["source"] == "carryover" and not row.get("multiple"):
            by_source[row["id"]] = row
    inherited = {}
    for choice in selected.values():
        if (choice["source_kind"] != "carryover" or not choice.get("task_only") or not choice["current_visit"]
                or choice["actor"] != visit["staff_id"] or choice["visit_version"] == visit["version"]):
            continue
        row = by_source.get(choice["source_id"])
        if not row or choice["scope_key"] != _single_key(row, choice["visit_version"]):
            continue
        key = row["key"]
        if key not in inherited or inherited[key]["check_id"] < choice["check_id"]:
            inherited[key] = choice
    return inherited


def _split_scopes(questions, carryovers):
    """Keep independent uses/lines separate even when they reference the same handover."""
    for row in carryovers.values():
        groups = _group_reviews(row)
        epoch = row.pop("_recheck_id", 0)
        if not groups:
            continue
        del questions[row["key"]]
        for scope, evidence in groups.items():
            key = _edition_key(row["key"], scope, evidence)
            if len(groups) > 1:
                editions = [(e["outcome_id"], e["version"]) for e in evidence]
                # A sibling's carried mark changes the handover version but not this use. A correction
                # to the source, evidence or order still retires its result. Keep old per-visit keys readable.
                row["legacy_key"] = key
                key = payload_hash(["split", row["id"], row["from_version"], row["order"], epoch, scope, editions])
                row["carried_note"] = ""
            questions[key] = dict(row, key=key, reviews=evidence, reply=evidence[0]["reply"], multiple=len(groups) > 1, scope={
                "inquiry_id": scope[0], "prescription_id": scope[1], "position": scope[2],
                "use_id": scope[3], "review_on": scope[4]})


def _support(data, day):
    for group in ("conflicts", "reviews", "changes"):
        for row in data[group]:
            if group == "changes" and row.get("comparison") != "changed":
                continue
            if row.get("day") and row["day"] > day:
                continue
            yield _question("state", row["key"], row["version"], row["label"], row["reason"], row["day"],
                            scope={"item": row["item"]}, status=row.get("status"), support_kind=group)


def material(db, patient, visit, ctx):
    """A missing provider leaves a visible gap. Authorization errors still stop the entire read."""
    missing = []
    questions = {}

    def collect(name, rows):
        try:
            found = list(rows)
        except (sqlite3.OperationalError, OSError):
            missing.append(name)
            return
        for row in found:
            questions.setdefault(row["key"], row)

    day = visit["visit_date"]
    collect("carryover", _carryovers(db, patient, visit))
    carryovers = {row["id"]: row for row in questions.values()}
    collect("outcome", _reviews(db, patient, day, carryovers, ctx))
    _split_scopes(questions, carryovers)
    try:
        observations = pharmacy_home_observations.history(db, patient)
    except (sqlite3.OperationalError, OSError):
        missing.append("observation")
        observations = []
    collect("observation", _observations(observations, day))
    try:
        support = pharmacy_state_review.summary(db, patient, ctx, observations=observations)
    except (sqlite3.OperationalError, OSError):
        support = {"status": "unavailable", "changes": [], "conflicts": [], "reviews": []}
    if support["status"] in ("unavailable", "missing", "partial"):
        missing.append("state")
    collect("state", _support(support, day))
    return questions, missing, support
