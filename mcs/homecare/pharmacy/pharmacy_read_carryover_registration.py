"""読取りと手入力の新規定期で採用した前回調剤案を、同じ取引の根拠と照合する。何も書かない。"""
from homecare_records import InvalidFields
import homecare_links
from mcs_util import payload_hash, positive
import pharmacy_prescriptions as prescriptions
import pharmacy_read_carryover_plan as carryover_plan
import pharmacy_read_session as read_session
import pharmacy_sources as sources

_ROUTES = {"manual", "paper_qr", "techo_qr"}
_ADOPTED = ("prep_groups", "pack_exclusions", "processing_candidates")
_REQUEST_KEYS = {"entry_route", "previous", "protected", "line_matches", "preview", "candidate_digest", "adopted"}


def _invalid():
    raise InvalidFields(["read_carryover"])


def _req(condition):
    if not condition:
        _invalid()


def _request(body):
    req = body.get("read_carryover")
    _req(isinstance(req, dict) and not set(req) - _REQUEST_KEYS)
    previous = req.get("previous")
    _req(req.get("entry_route") in _ROUTES and isinstance(previous, dict)
         and positive(previous.get("prescription_id")) and positive(previous.get("version")))
    _req(req.get("preview", False) in (True, False))
    _req(req.get("candidate_digest") is None or isinstance(req.get("candidate_digest"), str))
    adopted = req.get("adopted")
    if adopted is not None:
        _req(isinstance(adopted, dict) and not set(adopted) - set(_ADOPTED)
             and all(isinstance(adopted.get(name, []), list) for name in _ADOPTED))
    return req, adopted


def _read_binding(read):
    if read is None:
        return None
    terms = read["terms"]
    return {"id": read["id"], "source_kind": read.get("source_kind"), "source_version": read.get("source_version"),
            "read_key": terms.get("read_key"), "row_ids": terms.get("row_ids"),
            "unresolved_records": terms.get("unresolved_records")}


def _current(draft):
    return {"patient_id": draft.get("patient_id"), "source_key": draft.get("source_id"),
            "institution": draft.get("institution"), "department": draft.get("department"),
            "issued_on": draft.get("issued_on"), "prescription_kind": draft.get("prescription_kind"),
            "lines": [{**line, "position": position} for position, line in enumerate(draft["lines"], 1)],
            "mixes": draft.get("mixes") or []}


def _previous(db, key):
    rx = prescriptions.prescription(db, key, for_review=True, positions=True,
                                    include_instruction_state=True, include_empty_instructions=True)
    return {**rx, "source_key": sources.key_of(db, rx)}


def _shape_group(group, lines):
    positions = sorted(group.get("positions") or ())
    timings = group.get("timings") or sorted({timing for pos in positions for timing in (lines[pos - 1].get("timings") or ())})
    return {(group.get("kind"), tuple(positions), timing) for timing in timings}


def _in_draft(draft, adopted):
    lines = draft["lines"]
    shapes = set().union(*(_shape_group(group, lines) for group in draft.get("prep_groups", ()))) if draft.get("prep_groups") else set()
    for group in adopted.get("prep_groups", []):
        if (group.get("kind"), tuple(sorted(group.get("positions") or ())), (group.get("timings") or [None])[0]) not in shapes:
            return False
    for item in adopted.get("pack_exclusions", []):
        pos = item.get("position")
        if not positive(pos) or pos > len(lines):
            return False
        line = lines[pos - 1]
        if (line.get("pack_exclusion") or "") != (item.get("pack_exclusion") or "") or (line.get("pack_exclusion_note") or "") != (item.get("pack_exclusion_note") or ""):
            return False
    processing = {(group.get("kind"), tuple(sorted(group.get("positions") or ()))) for group in draft.get("prep_groups", ())}
    return all((item.get("kind"), tuple([item.get("position")])) in processing for item in adopted.get("processing_candidates", []))


def _plan_and_signature(db, req, draft, read):
    previous = _previous(db, req["previous"]["prescription_id"])
    current = _current(draft)
    planned = carryover_plan.plan_read_carryover(
        current, previous, entry_route=req["entry_route"], protected=req.get("protected"),
        line_matches=req.get("line_matches"), read=read)
    binding = {
        "patient_id": draft.get("patient_id"), "institution": draft.get("institution"), "department": draft.get("department"),
        "prescriber": draft.get("prescriber"), "previous": [previous["prescription_id"], previous["version"]],
        "previous_source": sources.group_key(previous["source_key"], previous.get("institution"), previous.get("department")),
        "previous_signature": [previous.get("prep_groups"), previous.get("instructions"), previous.get("paper_origin")],
        "timings": [line.get("timings") for line in draft["lines"]], "line_matches": req.get("line_matches"),
        "protected": req.get("protected"), "original": draft.get("paper_origin"), "read": _read_binding(read),
        "proposals": planned["proposals"]}
    return planned, payload_hash(binding), previous


def review(db, body, draft, read, ctx, *, base):
    """preview では候補と照合値を返し、実採用では同じ候補・下書き・読取条件を再照合する。"""
    req, adopted = _request(body)
    saving = "request_key" in body or "expected_digest" in body
    _req(not saving or adopted is not None)
    _req(not saving or not any(adopted.get(name) for name in _ADOPTED) or req.get("candidate_digest"))
    if adopted is None:
        adopted = {name: [] for name in _ADOPTED}
    _req(body.get("id") in (None, "") and not draft.get("copied_from") and not draft.get("copy_origin")
         and draft.get("prescription_kind") == "regular")
    route = req["entry_route"]
    _req((route == "manual") == (read is None))
    if read is not None:
        _req((route, read.get("source_kind")) in (("paper_qr", "rx"), ("techo_qr", "techo")))
    homecare_links.require_patient_scope(db, draft["patient_id"], ctx.allowed)
    planned, signature, previous = _plan_and_signature(db, req, draft, read)
    if req.get("candidate_digest") is not None:
        _req(req["candidate_digest"] == signature)
    if previous["version"] != req["previous"]["version"] or previous["patient_id"] != draft.get("patient_id") or previous.get("voided_at") is not None:
        _invalid()
    offered = {name: {payload_hash(item) for item in planned["proposals"][name]} for name in _ADOPTED}
    seen = set()
    for name in _ADOPTED:
        for item in adopted.get(name, []):
            marker = payload_hash([name, item])
            _req(marker not in seen and payload_hash(item) in offered[name])
            seen.add(marker)
    if any(adopted.get(name) for name in _ADOPTED):
        _req(_in_draft(draft, adopted))
        read_session.verify_carryover(read, adopted.get("prep_groups", []), exclusions=adopted.get("pack_exclusions", []))
    shown = {"read_carryover": {"candidate_digest": signature, **{name: planned[name] for name in
             ("proposals", "comparisons", "conflicts", "holds", "unresolved_checks", "day_reconciliations", "continuation")}}}
    evidence = None
    if any(adopted.get(name) for name in _ADOPTED):
        evidence = {"prescription_id": previous["prescription_id"], "version": previous["version"],
                    "entry_route": route, "candidate_digest": signature, "adopted": adopted,
                    "read": _read_binding(read), "line_matches": req.get("line_matches")}
    return payload_hash([base, signature, adopted]), evidence, shown
