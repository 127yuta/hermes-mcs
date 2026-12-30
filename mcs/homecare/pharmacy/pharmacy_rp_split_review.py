"""薬剤師が回答と照合した処方日数だけを、通常の処方訂正と同じ版に結び付ける。"""
from copy import deepcopy
import datetime

from homecare_records import InvalidFields
from homecare_store import Conflict
from mcs_util import payload_hash, positive
import pharmacy_expected as expected
from pharmacy_instruction_fields import calendar_span, count_weekdays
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


def _titration_covers(steps, start, end):
    """段階が適用期間を隙間なく埋めるときだけ、服用日を確定できる。"""
    if not steps or any(not step.get("starts_on") or not step.get("ends_on") for step in steps):
        return False
    ordered = sorted(steps, key=lambda entry: entry["starts_on"])
    if ordered[0]["starts_on"] != start or ordered[-1]["ends_on"] != end:
        return False
    for before, after in zip(ordered, ordered[1:]):
        following = (datetime.date.fromisoformat(before["ends_on"]) + datetime.timedelta(days=1)).isoformat()
        if after["starts_on"] != following:
            return False
    return True


def _schedule_dose_days(value, start, end):
    """共通の日程展開と同じ意味で、適用期間内の服用日数を数える。"""
    pattern = value["pattern"]
    span = calendar_span(start, end)
    if pattern in ("daily", "alternating"):
        return span
    if pattern == "every_other_day":
        return (span + 1) // 2
    if pattern == "weekdays":
        count = count_weekdays(start, end, value["weekdays"])
        return count or None
    if pattern == "specific_dates":
        dates = value["dates"]
        return len(dates) if start <= dates[0] and dates[-1] <= end else None
    if pattern == "cycle":
        if value.get("phase") not in ("on", "off"):
            return None
        on, cycle = value["on_days"], value["on_days"] + value["off_days"]
        if "cycles" in value and span > value["cycles"] * cycle:
            return None
        shift = on if value["phase"] == "off" else 0
        return sum(1 for offset in range(span) if (offset + shift) % cycle < on)
    if pattern == "titration" and _titration_covers(value["steps"], start, end):
        return span
    return None


def _fits_schedule(item, line, days):
    """確定した日程が行の日数より優先されても、短縮後の期間と正確に一致するか。"""
    value = item["value"]
    line_start = line.get("started_on")
    shortened = dict(line, days=days, ended_on=None)
    try:
        scoped = expected._scoped_schedule(item, line=shortened)
        start, detail = expected._schedule_dates(shortened, scoped)
    except (KeyError, TypeError, ValueError, OverflowError):
        return False
    if not start or detail is None:
        return False
    try:
        end = detail["end"].isoformat()
        span = calendar_span(start, end)
    except (KeyError, TypeError, ValueError, OverflowError):
        return False
    if (line_start and start != line_start) or span != days or value.get("calendar_days") not in (None, span):
        return False
    try:
        dose_days = _schedule_dose_days(value, start, end)
    except (KeyError, TypeError, ValueError, OverflowError):
        return False
    if value.get("dose_days") is not None:
        return dose_days == value["dose_days"]
    return dose_days is not None or value.get("pattern") == "prn_conditional"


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
