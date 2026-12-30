"""薬剤師が回答と照合した処方日数だけを、通常の処方訂正と同じ版に結び付ける。"""
from copy import deepcopy

from homecare_records import InvalidFields
from homecare_store import Conflict
from mcs_util import payload_hash, positive
import pharmacy_expected as expected
from pharmacy_instruction_fields import calendar_span
import pharmacy_instructions as instructions
import pharmacy_onetime_packaging as packaging
import pharmacy_onetime_store as onetime_store
import pharmacy_paper_lifecycle as paper
import pharmacy_prescriptions as prescriptions
import pharmacy_residual_evidence as residual_evidence
import pharmacy_residuals as residuals
import pharmacy_rp_split_plan as split
import pharmacy_staff


def _targets(request):
    if (not isinstance(request, dict) or request.keys() != {"inquiry_id", "expected_version", "days_by_line"}
            or not positive(request["inquiry_id"]) or not positive(request["expected_version"])):
        raise InvalidFields(["rp_split"])
    entries = request["days_by_line"]
    if not isinstance(entries, list) or not 1 <= len(entries) <= prescriptions.MAX_LINES:
        raise InvalidFields(["rp_split.days_by_line"])
    days = {}
    for entry in entries:
        if (not isinstance(entry, dict) or entry.keys() != {"position", "days"}
                or not positive(entry["position"]) or not positive(entry["days"]) or entry["position"] in days):
            raise InvalidFields(["rp_split.days_by_line"])
        days[entry["position"]] = entry["days"]
    return days


def _local_refs(change):
    if "position" in change:
        yield change
    previous = change.get("previous")
    if previous and "prescription_id" not in previous:
        yield previous


def _fits_schedule(item, line, days):
    """確定した日程が行の日数より優先されても、短縮後の期間と一致するか。"""
    value = item["value"]
    if any(value.get(key, days) != days for key in ("calendar_days", "dose_days")):
        return False
    start = item.get("starts_on") or line.get("started_on")
    if value.get("start_basis") == "unknown":
        start = None
    dates = value.get("dates", [])
    steps = value.get("steps", [])
    if dates:
        start = start or dates[0]
    if steps and all("starts_on" in step for step in steps):
        start = start or min(step["starts_on"] for step in steps)
    if item.get("ends_on") and (not start or calendar_span(start, item["ends_on"]) != days):
        return False
    if dates and (dates[0] < start or calendar_span(start, dates[-1]) != days):
        return False
    if value["pattern"] == "titration":
        total = sum(step.get("days", 0) for step in steps)
        if total > days or all("days" in step for step in steps) and total != days:
            return False
        for step in steps:
            for key in ("starts_on", "ends_on"):
                if key in step and (not start or not 1 <= calendar_span(start, step[key]) <= days):
                    return False
        if all("ends_on" in step for step in steps):
            return calendar_span(start, max(step["ends_on"] for step in steps)) == days
    return True


def _check_shortening(rx, days):
    if any(ref["position"] in days for change in rx.get("medication_changes", []) for ref in _local_refs(change)):
        raise InvalidFields(["rp_split.medication_changes"])
    for pos, line in enumerate(rx["lines"], 1):
        if pos not in days:
            continue
        for _, _, rules in expected.timing_schedules(rx, pos, expected.line_timings(line)):
            if any(not _fits_schedule(rule, line, days[pos]) for rule in rules):
                raise InvalidFields(["rp_split.instructions"])


def _candidate(db, key, version, request, ctx):
    if (not positive(ctx.staff_id) or (ctx.actor_context or {}).get("auth_method") != "session"
            or ctx.actor is not None and ctx.actor != ctx.staff_id):
        raise ValueError("auth_required")
    pharmacy_staff.require_pharmacist(db, ctx.staff_id, ctx.registry)
    days = _targets(request)
    rx = prescriptions.prescription(db, key, for_review=True, positions=True, include_empty_instructions=True,
                                    include_instruction_state=True)
    if not positive(version) or rx["version"] != version or rx["voided_at"] is not None:
        raise Conflict("version_conflict")
    answer = db.execute("""
        SELECT inquiry_id, patient_id, prescription_id, sent_prescription_version, status, answered_at, version
        FROM pharmacy_inquiries WHERE inquiry_id=? AND patient_id=? AND prescription_id=?
        AND sent_prescription_version=? AND version=? AND status='sent' AND sent_at IS NOT NULL
        AND answered_at IS NOT NULL AND length(trim(answer))>0""",
        (request["inquiry_id"], rx["patient_id"], key, version, request["expected_version"])).fetchone()
    if not answer:
        raise Conflict("version_conflict")
    if any(row["position"] != n for n, row in enumerate(rx["lines"], 1)):
        raise InvalidFields(["rp_split.lines"])
    if "onetime" in rx:
        packaging.source_binding(rx)
        marker = rx["onetime"]
        if packaging.classify(onetime_store._saved_inputs(db, rx)) != "onetime":
            raise InvalidFields(["rp_split.onetime"])
        rx["once_only"] = sorted({n for group in marker["targets"] for n in group["positions"]}
                                 | {item["position"] for item in marker.get("exclusions", [])})
    if rx.get("unreadable_targets") or any(row.get("unreadable_direction") for row in rx["lines"]):
        raise InvalidFields(["rp_split.lines"])
    if any("confirmation" in item.get("value", {}) for item in rx.get("instructions", [])):
        raise InvalidFields(["rp_split.instructions"])
    _check_shortening(rx, days)
    rx["residual_day_reasons"] = residuals.day_reasons(rx)
    evidence = residual_evidence.read(db, rx["patient_id"], key, allowed=ctx.allowed)
    result = split.plan(rx, {pos: {} for pos in days}, evidence, allowed=True, expected_version=version,
                        answer=dict(answer, expected_version=request["expected_version"], days_by_line=days))
    if result["error"]:
        raise InvalidFields([result["error"]])
    plan = result["plan"]
    # Every requested row must actually shorten and belong to an Rp that branches.
    branches = {}
    for link in plan["trace"]:
        branches.setdefault(link["old_rp"], set()).add(link["rp_no"])
    for pos, size in days.items():
        old = rx["lines"][pos - 1]
        if size == old["days"] or len(branches[old["rp_no"]]) < 2:
            raise InvalidFields(["answer.targets"])
    return rx, plan


def preview(db, key, body, ctx):
    """専用の読取り。処方や回答の自由文から変更対象を補わない。"""
    if key is None or body.keys() - {"actor", "id", "expected_version", "rp_split_preview"}:
        raise InvalidFields(["rp_split_preview"])
    try:
        _, plan = _candidate(db, key, body.get("expected_version"), body["rp_split_preview"], ctx)
    except InvalidFields as error:
        return {"plan": None, "error": error.fields[0]}
    except Conflict:
        return {"plan": None, "error": "version_conflict"}
    return {"plan": plan, "error": None}


def _check_sources(rx, plan, draft):
    ordered = sorted(plan["trace"], key=lambda row: row["line_no"])
    if "copy_row_ids" in draft and draft["copy_row_ids"] != [row["old_line"] for row in ordered]:
        raise InvalidFields(["rp_split.copy_row_ids"])
    origin = rx.get("paper_origin")
    if origin:
        origin = paper.clean_paper_origin(origin)
        origin["trace"]["row_ids"] = [row["original_line"] for row in ordered]
    if draft.get("paper_origin") != origin:
        raise InvalidFields(["rp_split.paper_origin"])
    numbers = {row["old_line"]: row["line_no"] for row in ordered}
    changes = deepcopy(rx.get("medication_changes", []))
    for change in changes:
        for ref in _local_refs(change):
            ref["position"] = numbers[ref["position"]]
    if draft.get("medication_changes", []) != changes or draft.get("medication_withdrawals"):
        raise InvalidFields(["rp_split.medication_changes"])
    orders = instructions.ordered_targets(rx["instructions"], numbers)
    for item, link in zip(orders, plan["review_instructions"], strict=True):
        item["targets"] = link["targets"]
    if draft.get("instructions", []) != orders:
        raise InvalidFields(["rp_split.instructions"])


def review(db, draft, version, request, ctx, *, onetime):
    """確認と保存の両方で正規化済みの全行を比較し、監査用の対応を返す。"""
    rx, plan = _candidate(db, draft["prescription_id"], version, request, ctx)
    if onetime != ({"echo": rx["onetime"]} if "onetime" in rx else None):
        raise InvalidFields(["rp_split.onetime"])
    if (any(draft[key] != rx[key] for key in prescriptions.HEADER_FIELDS)
            or any(draft[key] != plan[key] for key in ("lines", "prep_groups", "mixes"))):
        raise InvalidFields(["rp_split.lines"])
    _check_sources(rx, plan, draft)
    recorded = dict(request, prescription_version=version, trace=plan["trace"])
    uses = [row["existing_uses"] for row in plan["adjustments"]]
    draft["digest"] = payload_hash([draft["digest"], "rp_split", ctx.staff_id, recorded, uses])
    return recorded
