"""患者の調剤資料の履歴・照合と確定。処方の登録、用法の学習、調剤作業を行わない。"""
from __future__ import annotations

from contextlib import nullcontext
from dataclasses import asdict
import re

from homecare_auth import require_level
from homecare_document_contract import ContractError
import homecare_links as links
from homecare_records import InvalidFields, get, page, page_offset, record_id, require_actor, require_same_version
from homecare_store import Conflict, read_snapshot, transaction
import homecare_write_requests as receipts
from mcs_util import payload_hash, positive
import pharmacy_dispensing_comparison as comparison
import pharmacy_dispensing_lifecycle as lifecycle
import pharmacy_dispensing_sources as documents
import pharmacy_paper_lifecycle as paper
import pharmacy_prescriptions as prescriptions
import pharmacy_read_matches as matching
import pharmacy_read_session as session
import pharmacy_read_sources as origins
import pharmacy_sources
import pharmacy_staff

_SUMMARY = (*documents._HEADER, "read_source_id", "read_source_kind", "read_source_version", "patient_id",
            "state", "version", "created_at", "created_by", "updated_at", "updated_by")
_VERSION = ("state", "version", "prescription_id", "prescription_version", "created_at", "actor_staff_id", "reason")
_CHANGE = ("action", "reason", "prescription_id", "prescription_version", "pairs")
_PAGE = 20


def _compact(pairs):
    """Only the two positions or one position and its unmatched reason. No internal line fingerprints."""
    return [{key: row[key] for key in ("source_position", "prescription_position", "unmatched_reason")
             if row.get(key) is not None} for row in pairs]


def _edition(row):
    return {**{key: row[key] for key in _VERSION}, "pairs": _compact(row["pairs"])}


def _check_links(db, patient_id, source_id):
    # A restricted launch must not see a count or a partial reply even if just one old link is invalid.
    if db.execute("""SELECT 1 FROM pharmacy_dispensing_source_versions v
            LEFT JOIN pharmacy_prescriptions p ON p.prescription_id=v.prescription_id AND p.patient_id=?
            WHERE v.read_source_id=? AND v.prescription_id IS NOT NULL AND p.prescription_id IS NULL LIMIT 1""",
                  (patient_id, source_id)).fetchone():
        raise ValueError("not_found")


def _history(db, patient_id, source_id, actor, allowed):
    links.require_row_patient_scope(db, "pharmacy_dispensing_sources", "read_source_id", source_id, allowed)
    doc = documents.history(db, patient_id, source_id, actor=actor, allowed=allowed)
    _check_links(db, patient_id, source_id)
    if not doc["versions"] or any(doc[k] != doc["versions"][-1][k] for k in ("version", "state")):
        raise Conflict("version_conflict")
    if documents.outdated_sources(db, patient_id, [doc]):
        doc["state"] = "stale"
    return doc


def _source(doc):
    return {**{key: doc[key] for key in _SUMMARY}, "lines": [comparison._original(row) for row in doc["lines"]]}


def _revision(params, current):
    if ("revision" in params or page_offset(params)) and params.get("revision") != str(current):
        raise Conflict("version_conflict")
    return str(current)


def _history_actor(params, ctx):
    actor = (ctx.actor_context or {}).get("staff_id")
    if actor is None and "actor" in params:
        actor = record_id(params["actor"])
    return actor


def attach_prescription_reviews(db, patient_id, records, params, ctx):
    """Summarize the page, but load reviewed rows only for an explicitly opened prescription."""
    if not records:
        return
    _attach_reviews(db, patient_id, records, ctx, _history_actor(params, ctx), detail="id" in params)


def attach_correction_reviews(db, draft, ctx):
    """Show linked documents, without assigning old row positions to an edited prescription."""
    actor = ctx.staff_id or ctx.actor
    if actor is not None:
        _attach_reviews(db, draft["patient_id"], [draft], ctx, actor, detail=True, editing=True)


def _attach_reviews(db, patient_id, records, ctx, actor, *, detail, editing=False):
    if actor is not None:
        documents._access(db, patient_id, actor, ctx.allowed)
    # Keep the prescription visible, but never project a link against an incomplete course.
    records = [record for record in records if not record.get("unreadable_targets")]
    if not records:
        return
    reviews = []
    recheck = set()
    if actor is not None:
        targets = {record["prescription_id"]: record for record in records}
        editions = documents.linked_editions(db, patient_id, prescription_ids=tuple(targets))
        if not detail:
            stale = documents.stale_links(db, editions, targets)
            for source_id, edition in editions.items():
                if source_id not in stale:
                    targets[edition["prescription_id"]]["has_linked_dispensing"] = True
            return
        if editing and not editions:
            return
        patient_version = get(db, "patient", patient_id)["version"]
        if editing:
            # A manual prescription can also have a dispensing link. Only a paper edition needs a seal.
            draft, = records
            projected = {**draft, "version": draft["current_version"] + 1}
            if origin := draft.get("paper_origin"):
                digest = paper.edition_work_digest(db, draft["prescription_id"], origin)
                projected["paper_origin"] = {**origin, "work_digest": digest}
            recheck = documents.stale_links(db, editions, {draft["prescription_id"]: projected}, editing=True)
        for source_id, edition in editions.items():
            if not edition["eligible"]:
                continue
            rx_id = edition["prescription_id"]
            links.require_row_patient_scope(db, "pharmacy_dispensing_sources", "read_source_id", source_id, ctx.allowed)
            _check_links(db, patient_id, source_id)
            review = comparison.compare(
                db, ctx.registry, patient_id, actor=actor, allowed=ctx.allowed,
                expected_patient_version=patient_version,
                prescription_id=rx_id, prescription_version=edition["current_version"],
                read_source_id=source_id, expected_version=edition["version"])
            if review["relation"]["status"] not in ("current", "same_content"):
                continue
            review["pairs"] = _compact(review["pairs"])
            if source_id in recheck:
                review.update(pairs=[], comparisons=[], fields={})
                review.pop("instruction_comparison")
            else:
                review["instruction_comparison"] = comparison.instruction_summary(review["instruction_comparison"])
            reviews.append(review)
            targets[rx_id]["has_linked_dispensing"] = True
    if detail and (reviews or (not editing and records[0].get("paper_origin"))):
        record, = records
        record["three_layer"] = paper.three_layer_view_for_prescription(
            db, record["prescription_id"], record, reviews=reviews)
        if any(review["source"]["read_source_id"] in recheck for review in reviews):
            record["three_layer"]["recheck_dispensing"] = True


def read(db, params, ctx):
    """Serve this patient's retained history, including voids, even when new scans are disabled."""
    if params.keys() - {"patient", "actor", "id", "offset", "revision"}:
        raise ValueError("bad_request")
    patient_id = record_id(params.get("patient"))
    actor = _history_actor(params, ctx)
    with nullcontext() if db.in_transaction else read_snapshot(db):
        require_actor(db, actor)
        links.require_patient_scope(db, patient_id, ctx.allowed)
        if "id" not in params:
            # No document is deleted, and every transition increments its version.
            total = db.execute("SELECT coalesce(sum(version),0) FROM pharmacy_dispensing_sources WHERE patient_id=?",
                               (patient_id,)).fetchone()[0]
            revision = _revision(params, total)

            def headers(limit, offset):
                rows = db.execute(documents._HEADERS + " ORDER BY d.dispensed_on DESC,d.read_source_id DESC "
                                  "LIMIT ? OFFSET ?", (patient_id, limit, offset))
                items = [{key: row[key] for key in _SUMMARY} for row in rows]
                stale = documents.outdated_sources(db, patient_id, items)
                for item in items:
                    if item["read_source_id"] in stale:
                        item["state"] = "stale"
                return items

            return {**page(headers, params, size=_PAGE), "revision": revision}
        doc = _history(db, patient_id, record_id(params["id"]), actor, ctx.allowed)
        revision = _revision(params, doc["version"])
        offset = page_offset(params)
        versions, count = [], 0
        for index in range(len(doc["versions"]) - offset - 1, -1, -1):
            row = doc["versions"][index]
            if len(versions) == _PAGE or count + len(row["pairs"]) > prescriptions.MAX_LINES ** 2:
                break
            versions.append(_edition(row))
            count += len(row["pairs"])
        return {"record": {**_source(doc), "versions": versions}, "revision": revision,
                "more": offset + len(versions) < len(doc["versions"])}


def _validate(body, *, saving):
    """Keep client-editable fields disjoint from the server-held source and clinical prescription."""
    action = body.get("action")
    if action not in ("hold", "link", "unlink", "void", "restore"):
        raise InvalidFields(["action"])
    short = "read_id" in body
    if (short and action not in ("hold", "link") or not short and action == "hold"
            or short and ("read_source_id" in body or "expected_version" in body)):
        raise InvalidFields(["read_id", "read_source_id"])
    required, optional = {"action", "patient_id", "expected_patient_version"}, {"actor"}
    if short:
        required.add("read_id")
        optional.add("patient_confirmed")
        if "patient_confirmed" in body and body["patient_confirmed"] is not True:
            raise InvalidFields(["patient_confirmed"])
        if session.token(body["read_id"]) is None:
            raise ContractError("scan_expired")
    else:
        required.update(("read_source_id", "expected_version"))
    if action == "link":
        required.update(("prescription_id", "prescription_version"))
        (required if saving else optional).add("pairs")
        if not saving:
            optional.add("offset")
        if "pairs" in body:
            pairs = body["pairs"]
            if (not isinstance(pairs, list) or not 1 <= len(pairs) <= prescriptions.MAX_LINES ** 2
                    or any(not isinstance(row, dict) or None in row.values() for row in pairs)):
                raise InvalidFields(["pairs"])
    elif action != "hold":
        required.add("reason")
    if saving:
        required.add("request_key")
    if saving or page_offset(body):
        required.add("expected_digest")
    if missing := required - body.keys():
        raise InvalidFields(missing)
    if body.keys() - required - optional:
        raise InvalidFields(["values"])
    for key in ("patient_id", "expected_patient_version", "read_source_id", "expected_version",
                "prescription_id", "prescription_version"):
        if key in body and not positive(body[key]):
            raise InvalidFields([key])
    if "expected_digest" in body:
        digest = body["expected_digest"]
        if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
            raise InvalidFields(["expected_digest"])


def _authorize(db, body, ctx):
    if (not positive(ctx.staff_id) or not positive(ctx.actor) or ctx.staff_id != ctx.actor
            or "actor" in body and (not positive(body["actor"]) or body["actor"] != ctx.actor)):
        raise ValueError("actor_required")
    require_level("nonclinical_write")
    if body["action"] == "hold":
        require_actor(db, ctx.actor)
    else:
        pharmacy_staff.require_pharmacist(db, ctx.actor, ctx.registry)
    patient = body["patient_id"]
    links.require_patient_scope(db, patient, ctx.allowed)
    require_same_version(get(db, "patient", patient), body["expected_patient_version"])
    return {"actor": ctx.actor, "allowed": ctx.allowed, "expected_patient_version": body["expected_patient_version"]}


def _scope(ctx):
    return None if ctx.allowed is None else sorted(ctx.allowed)


def _candidates(db, patient, source, target):
    """Keep the full same-day and same-source revisions, independent of the five displayed suggestions."""
    day = source["dispensed_on"]
    spelling = source["source_institution"], source["source_department"] or ""
    identity = pharmacy_sources.match_identities(db, [spelling])[spelling]
    current = {**identity, "institution": spelling[0], "department": spelling[1],
               "source_institution_code": source["source_institution_code"]}
    headers = prescriptions.history_headers(db, patient, for_matching=True)
    related = [(row["prescription_id"], row["version"], row["source_key"]) for row in headers
               if row["issued_on"] <= day and (row["issued_on"] == day or row["prescription_id"] == target
                                               or matching._source_reason(current, dict(row)))]
    other = db.execute("""SELECT read_source_id, version FROM pharmacy_dispensing_sources
        WHERE patient_id=? AND dispensed_on=? AND state!='voided' ORDER BY read_source_id""", (patient, day))
    return [identity, related, [tuple(row) for row in other]]


def _change(body, access, source_id, version):
    return {**access, "read_source_id": source_id, "expected_version": version,
            **{key: body[key] for key in _CHANGE if key in body}}


def _review(db, body, ctx, access, *, saving=False):
    """Derive all display and confirmation data in the same snapshot, or again under the write lock."""
    action, patient = body["action"], body["patient_id"]
    short = "read_id" in body
    evidence = {"actor": ctx.actor, "allowed": _scope(ctx), "patient": patient,
                "patient_version": access["expected_patient_version"]}
    shown = {"action": action, "patient_id": patient, "patient_version": access["expected_patient_version"]}
    if short:
        identity = {"read_id": body["read_id"], "patient_confirmed": body.get("patient_confirmed", False)}
        held, rows = documents.verified_section(db, ctx.registry, patient, **access, **identity)
        active, _ = origins.registered(db, [held.read_key], patient_id=patient)
        if active:
            if active[held.read_key]["patient_id"] != patient:
                raise ContractError("scan_expired")
            raise Conflict("read_registered")
        evidence.update(identity, read_key=held.read_key, generation=asdict(held.generation))
        shown["patient_confirmed"] = identity["patient_confirmed"]
        if action == "hold":
            shown["source"] = {**{k: getattr(held, k) for k in documents._HEADER}, "read_source_id": None,
                               "read_source_kind": held.source_kind, "read_source_version": held.source_version,
                               "version": None, "state": "preview",
                               "lines": [comparison._original(row) for row in rows]}
    else:
        source_id, version = body["read_source_id"], body["expected_version"]
        identity = {"read_source_id": source_id, "expected_version": version}
        if action == "link":
            _, generation = session.gate(db, ctx.registry, actor=ctx.actor, patient_id=patient, allowed=ctx.allowed)
            evidence["generation"] = asdict(generation)
            _check_links(db, patient, source_id)
        else:
            doc = _history(db, patient, source_id, ctx.actor, ctx.allowed)
            require_same_version(doc, version)
            shown.update(source=_source(doc), current=_edition(doc["versions"][-1]), reason=body["reason"])
        if not saving and (action != "link" or "pairs" in body):
            lifecycle.review(db, ctx.registry, patient, **_change(body, access, source_id, version))

    offset = page_offset(body)
    if action == "link":
        size = 0 if saving else prescriptions.MAX_LINES
        result = comparison.compare(db, ctx.registry, patient, **access, **identity,
                                    prescription_id=body["prescription_id"],
                                    prescription_version=body["prescription_version"],
                                    pairs=body.get("pairs"), comparison_page=(offset, size), for_link=True)
        if result["source"]["state"] not in ("preview", "pending", "stale"):
            raise Conflict("version_conflict")
        evidence["line_facts"] = result.pop("comparison_revision")
        comparisons = result.pop("comparisons")
        result["unmatched"] = _compact(result["unmatched"])
        shown.update(result)
    if action in ("hold", "link"):
        evidence["candidates"] = _candidates(db, patient, shown["source"], body.get("prescription_id"))
    # All positions and both sets of facts are bound, regardless of the displayed page.
    digest = None if action == "link" and "pairs" not in body else payload_hash([shown, evidence])
    if "expected_digest" in body and digest != body["expected_digest"]:
        raise InvalidFields(["expected_digest"])
    if action == "link" and not saving:
        if offset:
            shown = {"action": action, "comparison_count": shown["comparison_count"]}
        # The client keeps its submitted edges. Echo only matched positions on this page, never adopt a proposal.
        shown.update(comparisons=comparisons, pairs=_compact(comparisons) if "pairs" in body else [],
                     more_comparisons=offset + len(comparisons) < shown["comparison_count"])
    return {**shown, "digest": digest}


def preview(db, body, op, ctx):
    """A POST read. Unselected proposals never produce a digest that can authorize a save."""
    _validate(body, saving=False)
    return _review(db, body, ctx, _authorize(db, body, ctx))


def _save(db, body, ctx, access):
    _review(db, body, ctx, access, saving=True)
    patient = body["patient_id"]
    if "read_id" in body:
        held = documents.create_tx(db, ctx.registry, patient, body["read_id"], **access,
                                   patient_confirmed=body.get("patient_confirmed", False))
        ctx.confirmed_reads.add(body["read_id"])
        if body["action"] == "hold":
            return {"record": held}
        source_id, version = held["read_source_id"], held["version"]
    else:
        source_id, version = body["read_source_id"], body["expected_version"]
    return {"record": lifecycle.change_tx(db, ctx.registry, patient, **_change(body, access, source_id, version))}


def _recheck(db, body, record):
    """Recheck the actual saved edition, not the old version from the submitted request."""
    patient, source_id = body["patient_id"], record["read_source_id"]
    if record["patient_id"] != patient or source_id != body.get("read_source_id", source_id):
        raise Conflict("version_conflict")
    _check_links(db, patient, source_id)
    current = db.execute("""SELECT d.version,d.state,v.prescription_id,v.prescription_version,
            p.version AS current_version,p.voided_at
        FROM pharmacy_dispensing_sources d
        JOIN pharmacy_dispensing_source_versions v USING(read_source_id,version,state)
        LEFT JOIN pharmacy_prescriptions p ON p.prescription_id=v.prescription_id AND p.patient_id=d.patient_id
        WHERE d.patient_id=? AND d.read_source_id=?""", (patient, source_id)).fetchone()
    if (current is None or any(current[key] != record.get(key)
                               for key in ("version", "state", "prescription_id", "prescription_version"))
            or current["prescription_version"] != current["current_version"] or current["voided_at"] is not None):
        raise Conflict("version_conflict")


def reconcile(db, body, op, ctx):
    """Keep the receipt minimal. A retry checks authority and live targets without reopening a consumed read."""
    _validate(body, saving=True)
    with transaction(db):
        access = _authorize(db, body, ctx)
        # The shared receipt accepts a wider launch on replay. A scan belongs to one exact launch scope.
        request = {**body, "actor": ctx.actor, "_scope": _scope(ctx)}
        answer = receipts.once(db, "pharmacy/" + op, request, lambda clean: _save(db, clean, ctx, access),
                               staff_id=ctx.staff_id, allowed=ctx.allowed, registry=ctx.registry)
        _recheck(db, body, answer["record"])
        return answer


def validate_combined(body, *, saving):
    """Validate optional ``dispensing_link`` bundled with ``prescription.preview`` / ``prescription.create``."""
    link = body.get("dispensing_link")
    if link is None:
        return None
    if not isinstance(link, dict):
        raise InvalidFields(["dispensing_link"])
    short = "read_id" in link
    if short and ("read_source_id" in link or "expected_version" in link):
        raise InvalidFields(["dispensing_link"])
    required = {"read_id"} if short else {"read_source_id", "expected_version"}
    optional = {"paper_patient_confirmed"}
    if short:
        optional.add("patient_confirmed")
    (required if saving else optional).add("pairs")
    if missing := required - link.keys():
        raise InvalidFields([f"dispensing_link.{key}" for key in sorted(missing)])
    if link.keys() - required - optional:
        raise InvalidFields(["dispensing_link"])
    if "paper_patient_confirmed" in link and link["paper_patient_confirmed"] is not True:
        raise InvalidFields(["dispensing_link.paper_patient_confirmed"])
    if short:
        if "patient_confirmed" in link and link["patient_confirmed"] is not True:
            raise InvalidFields(["dispensing_link.patient_confirmed"])
        if session.token(link["read_id"]) is None:
            raise ContractError("scan_expired")
    else:
        for key in ("read_source_id", "expected_version"):
            if not positive(link[key]):
                raise InvalidFields([f"dispensing_link.{key}"])
    if "pairs" in link:
        pairs = link["pairs"]
        if (not isinstance(pairs, list) or not 1 <= len(pairs) <= prescriptions.MAX_LINES ** 2
                or any(not isinstance(row, dict) or None in row.values() for row in pairs)):
            raise InvalidFields(["dispensing_link.pairs"])
    if not positive(body.get("expected_patient_version")):
        raise InvalidFields(["expected_patient_version"])
    if type(body.get("confirm_periods", False)) is not bool:
        raise InvalidFields(["confirm_periods"])
    if saving and (not isinstance(body.get("expected_digest"), str)
                   or not re.fullmatch("[0-9a-f]{64}", body["expected_digest"])):
        raise InvalidFields(["expected_digest"])
    return link


def _combined_access(db, body, patient_id, ctx):
    if (not positive(ctx.actor) or (ctx.staff_id is not None and (not positive(ctx.staff_id) or ctx.staff_id != ctx.actor))
            or "actor" in body and (not positive(body["actor"]) or body["actor"] != ctx.actor)):
        raise ValueError("actor_required")
    require_level("nonclinical_write")
    pharmacy_staff.require_pharmacist(db, ctx.actor, ctx.registry)
    links.require_patient_scope(db, patient_id, ctx.allowed)
    require_same_version(get(db, "patient", patient_id), body["expected_patient_version"])
    return {"actor": ctx.actor, "allowed": ctx.allowed, "expected_patient_version": body["expected_patient_version"]}


def review_combined(db, body, draft, read, ctx, *, saving=False, verify_digest=True):
    """Compare one dispensing source against a new prescription draft and bind both into one digest."""
    link = validate_combined(body, saving=saving)
    if link is None:
        return None
    patient = draft["patient_id"]
    access = _combined_access(db, body, patient, ctx)
    short = "read_id" in link
    same_read = short and read is not None and link["read_id"] == read["id"]
    if read is not None and read.get("source_kind") == "techo" and not same_read:
        raise InvalidFields(["dispensing_link"])
    # A held book proves nothing about the identity on a newly scanned paper.
    paper_match = read["patient_match"] if read and read["source_kind"] == "rx" else "not_paper"
    paper_confirmed = link.get("paper_patient_confirmed", False)
    if paper_match not in ("not_paper", "match", "unknown") or paper_confirmed != (paper_match == "unknown"):
        raise InvalidFields(["dispensing_link.paper_patient_confirmed"])
    evidence = {"actor": ctx.actor, "allowed": _scope(ctx), "patient": patient,
                "patient_version": access["expected_patient_version"],
                "confirm_periods": bool(body.get("confirm_periods", False)), "same_read": same_read}
    if paper_match != "not_paper":
        evidence.update(paper_patient_match=paper_match, paper_patient_confirmed=paper_confirmed)
    if short:
        confirmed = link.get("patient_confirmed", False)
        held, rows = documents.verified_section(db, ctx.registry, patient, link["read_id"], **access,
                                                patient_confirmed=confirmed)
        if not same_read:
            active, _ = origins.registered(db, [held.read_key], patient_id=patient)
            if active:
                if active[held.read_key]["patient_id"] != patient:
                    raise ContractError("scan_expired")
                raise Conflict("read_registered")
        evidence.update(read_id=link["read_id"], patient_confirmed=confirmed,
                        read_key=held.read_key, generation=asdict(held.generation))
        document = {**{k: getattr(held, k) for k in documents._HEADER}, "read_source_kind": held.source_kind,
                    "read_source_version": held.source_version, "read_source_id": None, "version": None,
                    "state": "preview", "lines": rows}
    else:
        source_id, version = link["read_source_id"], link["expected_version"]
        _, generation = session.gate(db, ctx.registry, actor=ctx.actor, patient_id=patient, allowed=ctx.allowed)
        evidence.update(read_source_id=source_id, expected_version=version, generation=asdict(generation))
        document = _history(db, patient, source_id, ctx.actor, ctx.allowed)
        require_same_version(document, version)
        if document["state"] not in ("pending", "stale"):
            raise Conflict("version_conflict")

    if draft["issued_on"] > document["dispensed_on"]:
        if paper_match != "not_paper":
            raise InvalidFields(["dispensing_link.dispensed_on"])
        raise Conflict("version_conflict")
    originals = [comparison._original(row) for row in document["lines"]]
    _, prescribed, dispensed = comparison.comparison_lines(draft, range(1, len(draft["lines"]) + 1), originals)
    reviewed = []
    if "pairs" in link:
        edges = documents.checked_edges(link["pairs"], set(dispensed), {pos: None for pos in prescribed})
        reviewed = _compact([{"source_position": left, "prescription_position": right, "unmatched_reason": reason}
                             for left, right, _, reason in sorted(edges, key=lambda row: (row[0] or 0, row[1] or 0))])
        proposals = []
        unmatched = [row for row in reviewed if row.get("unmatched_reason")]
    else:
        proposals, unmatched = comparison._proposals(prescribed, dispensed)
    matched = [(row["prescription_position"], row["source_position"]) for row in reviewed or proposals
               if row.get("prescription_position") is not None and row.get("source_position") is not None]
    comparisons = [{"prescription_position": i, "source_position": j,
                    "fields": comparison._differences(prescribed[i], dispensed[j])} for i, j in matched]
    source = {k: document[k] for k in (*documents._HEADER, "read_source_id", "read_source_kind",
                                       "read_source_version", "state", "version")}
    evidence["candidates"] = _candidates(db, patient, source, None)
    facts = [{pos: {k: v for k, v in row.items() if k != "measure"} for pos, row in side.items()}
             for side in (prescribed, dispensed)]
    evidence["line_facts"] = payload_hash(facts)
    instructions = comparison.compare_instructions(db, draft, document, reviewed or proposals)
    evidence["instruction_digest"] = instructions["digest"]
    shown = {"source": {**source, "lines": originals}, "fields": comparison.document_fields(draft, source),
             "instruction_comparison": comparison.instruction_summary(instructions),
             "proposals": proposals, "pairs": reviewed,
             "unmatched": _compact(unmatched), "comparisons": comparisons}
    ready = "pairs" in link and ("registration" not in draft or "registration_choice" in body)
    digest = payload_hash([draft["digest"], shown, evidence]) if ready else None
    # 前回からの引継ぎがある要求は、このダイジェストを含む引継ぎ側の値を呼出元が照合する。
    if saving and verify_digest and digest != body.get("expected_digest"):
        raise InvalidFields(["expected_digest"])
    return {"dispensing_link": shown, "digest": digest}


def link_combined_tx(db, body, record, read, ctx):
    """Attach one dispensing source to the newly created (and possibly period-confirmed) prescription edition."""
    link = body.get("dispensing_link")
    if link is None:
        return None
    patient = record["patient_id"]
    access = _combined_access(db, body, patient, ctx)
    if "read_id" in link:
        same_read = read is not None and link["read_id"] == read["id"]
        shared_id = None
        if same_read:
            row = db.execute("SELECT read_source_id FROM pharmacy_read_prescriptions WHERE prescription_id=?",
                             (record["prescription_id"],)).fetchone()
            if row is None:
                raise Conflict("version_conflict")
            shared_id = row["read_source_id"]
        held = documents.create_tx(db, ctx.registry, patient, link["read_id"], **access,
                                   read_source_id=shared_id,
                                   patient_confirmed=link.get("patient_confirmed", False))
        ctx.confirmed_reads.add(link["read_id"])
        source_id, source_version = held["read_source_id"], held["version"]
    else:
        source_id, source_version = link["read_source_id"], link["expected_version"]
    return lifecycle.change_tx(db, ctx.registry, patient, **access, read_source_id=source_id,
                               expected_version=source_version, action="link",
                               prescription_id=record["prescription_id"],
                               prescription_version=record["version"], pairs=link["pairs"])


def recheck_combined(db, body, answer, ctx):
    """Recheck pharmacist authority and live dispensing link on replay of a combined registration."""
    if body.get("dispensing_link") is None:
        return
    pharmacy_staff.require_pharmacist(db, ctx.actor, ctx.registry)
    source = answer.get("dispensing_source")
    if not isinstance(source, dict):
        raise Conflict("version_conflict")
    patient = answer["record"]["patient_id"]
    check_body = {"patient_id": patient}
    if "read_source_id" in body["dispensing_link"]:
        check_body["read_source_id"] = body["dispensing_link"]["read_source_id"]
    _recheck(db, check_body, source)
    if (source.get("prescription_id") != answer["record"]["prescription_id"]
            or source.get("prescription_version") != answer["record"]["version"]):
        raise Conflict("version_conflict")
