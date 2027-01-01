"""薬剤師が回答と照合した処方日数だけを、通常の処方訂正と同じ版に結び付ける。"""
from copy import deepcopy

from homecare_records import InvalidFields
from homecare_store import Conflict
from mcs_util import payload_hash, positive
import pharmacy_dose_schedule as schedules
import pharmacy_expected as expected
import pharmacy_instructions as instructions
import pharmacy_medication_changes as medication
import pharmacy_onetime_packaging as packaging
import pharmacy_onetime_store as onetime_store
import pharmacy_paper_lifecycle as paper
import pharmacy_prescriptions as prescriptions
import pharmacy_residual_course_offer as course_offer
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
    base = {"position", "days"}
    selected = base | {"course_action", "course_revision"}
    for entry in entries:
        if (not isinstance(entry, dict) or entry.keys() not in (base, selected, selected | {"item_key"})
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


def _renumbered_changes(rx, numbers):
    """分けた後の行番号に合わせた薬の扱い。他の処方への参照は変えない。"""
    changes = deepcopy(rx.get("medication_changes", []))
    for change in changes:
        for ref in _local_refs(change):
            ref["position"] = numbers[ref["position"]]
    return changes


def _check_shortening(rx, days, edits):
    # 転院の記録は次回の要確認だけに使い、今回の服用期間を指さないので短縮を妨げない。
    if any(ref["position"] in days for change in medication.dose_changes(rx.get("medication_changes"))
           for ref in _local_refs(change)):
        raise InvalidFields(["rp_split.medication_changes"])
    targets = paper._paper_targets(rx["paper_origin"], rx["lines"]) if rx.get("paper_origin") else None
    for pos, line in enumerate(rx["lines"], 1):
        if pos not in days:
            continue
        if period := edits[pos].get("supply"):
            line = {**line, **period}
        slots = expected.resolve_line_timings(line)
        rules = {id(rule): rule for _, _, items in expected.timing_schedules(rx, pos, slots) for rule in items}
        if targets and targets[pos - 1]:
            end = prescriptions.period_end(line.get("started_on"), days[pos])
            if paper.has_untranscribed_special_schedule(targets[pos - 1], line, list(rules.values()),
                                                         slots=slots, ends=(end,)):
                raise InvalidFields(["rp_split.instructions"])
        if not schedules.fits_calendar_days(line, list(rules.values()), slots, days[pos]):
            raise InvalidFields(["rp_split.instructions"])


def _source(db, key, version, ctx):
    if (not positive(ctx.staff_id) or (ctx.actor_context or {}).get("auth_method") != "session"
            or ctx.actor is not None and ctx.actor != ctx.staff_id):
        raise ValueError("auth_required")
    pharmacy_staff.require_pharmacist(db, ctx.staff_id, ctx.registry)
    rx = prescriptions.prescription(db, key, for_review=True, positions=True, include_empty_instructions=True,
                                    include_instruction_state=True)
    if not positive(version) or rx["version"] != version or rx["voided_at"] is not None:
        raise Conflict("version_conflict")
    return rx


def course_preview(db, key, body, ctx):
    """回答の前は参考日数だけを提示する。試算では処方も残薬明細も変えない。"""
    if key is None or body.keys() - {"actor", "id", "expected_version", "residual_course_preview"}:
        raise InvalidFields(["residual_course_preview"])
    rx = _source(db, key, body.get("expected_version"), ctx)
    return course_offer.offer(db, rx, body["residual_course_preview"], actor=ctx.staff_id)


def _course_edits(db, rx, request, actor):
    """下書き・保存で同じ条件を読み直す。画面から日付や残数を受け取らない。"""
    edits, decisions = {}, []
    for entry in request["days_by_line"]:
        pos = entry["position"]
        edits[pos] = {}
        if "course_action" not in entry:
            continue
        action = entry["course_action"]
        if action not in ("shorten", "residual_first") or not isinstance(entry["course_revision"], str):
            raise InvalidFields(["rp_split.course_action"])
        check = {k: entry[k] for k in ("position", "days", "item_key") if k in entry}
        check.update(inquiry_id=request["inquiry_id"], expected_version=request["expected_version"])
        shown = course_offer.offer(db, rx, check, actor=actor)
        if entry["course_revision"] != shown["revision"]:
            raise Conflict("version_conflict")
        if action not in shown["periods"]:
            raise InvalidFields(["rp_split.course_action"])
        periods = shown["periods"][action]
        edits[pos]["supply"] = periods["supply"]
        decisions.append(dict(original_position=pos, action=action, **periods,
                              item_key=shown["item_key"], item_version=shown["item_version"],
                              on_hand_days=shown["on_hand_days"], remaining_quantity=shown["remaining_quantity"],
                              remainder_quantity=shown["remainder_quantity"], daily_quantity=shown["daily_quantity"],
                              unit=shown["unit"]))
    return edits, decisions


def _candidate(db, key, version, request, ctx):
    rx = _source(db, key, version, ctx)
    days = _targets(request)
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
    edits, decisions = _course_edits(db, rx, request, ctx.staff_id)
    _check_shortening(rx, days, edits)
    rx["residual_day_reasons"] = residuals.daily_day_reasons(rx)
    evidence = residual_evidence.read(db, rx["patient_id"], key, allowed=ctx.allowed)
    result = split.plan(rx, edits, evidence, allowed=True, expected_version=version,
                        answer=dict(answer, expected_version=request["expected_version"], days_by_line=days))
    if result["error"]:
        raise InvalidFields([result["error"]])
    plan = result["plan"]
    # 保存で取下げを求める案は返さない。同じ内容の行は、分けた後にどの行の記録か分からないことがある。
    numbers = {link["old_line"]: link["line_no"] for link in plan["trace"]}
    try:
        medication.check_retained(rx, _renumbered_changes(rx, numbers), plan["lines"])
    except InvalidFields:
        raise InvalidFields(["rp_split.medication_changes"]) from None
    # An explicit course can change even when a single drug occupies the entire Rp.
    branches = {}
    for link in plan["trace"]:
        branches.setdefault(link["old_rp"], set()).add(link["rp_no"])
    for pos, size in days.items():
        old = rx["lines"][pos - 1]
        if size == old["days"] or not edits[pos] and len(branches[old["rp_no"]]) < 2:
            raise InvalidFields(["answer.targets"])
    if not _confirmations_retained(rx, plan, set(days)):
        raise InvalidFields(["rp_split.confirmation"])
    return rx, plan, decisions


def _carried(rx, plan):
    """元の指示と原本の対応を、分離案の行と剤の順へ置き換える。内容と確認は変えない。"""
    ordered = sorted(plan["trace"], key=lambda row: row["line_no"])
    orders = instructions.ordered_targets(rx["instructions"], {row["old_line"]: row["line_no"] for row in ordered})
    for item, link in zip(orders, plan["review_instructions"], strict=True):
        item["targets"] = link["targets"]
    origin = rx.get("paper_origin")
    if origin:
        origin = paper.clean_paper_origin(origin)
        origin["trace"]["row_ids"] = [row["original_line"] for row in ordered]
    return dict(plan, instructions=orders, paper_origin=origin)


def _confirmations_retained(rx, plan, changed):
    """保存時の通常の訂正と同じ行の見分け方（原本の行、時点コードの引継ぎ元）で確認を照合する。"""
    after = _carried(rx, plan)
    old_ids = new_ids = None
    if not after["paper_origin"] and any(map(any, paper.registered_codes(rx))):
        old_ids = range(1, len(rx["lines"]) + 1)
        new_ids = [row["old_line"] for row in sorted(plan["trace"], key=lambda row: row["line_no"])]
    before = dict(rx, lines=prescriptions._instruction_lines(rx["lines"], rx, old_ids))
    after["lines"] = prescriptions._instruction_lines(after["lines"], after, new_ids)
    return instructions.confirmations_retained(before, after, changed)


def _checked(items):
    return [item for item in items if "confirmation" in item.get("value", {})]


def preview(db, key, body, ctx):
    """専用の読取り。処方や回答の自由文から変更対象を補わない。"""
    if key is None or body.keys() - {"actor", "id", "expected_version", "rp_split_preview"}:
        raise InvalidFields(["rp_split_preview"])
    try:
        _, plan, _ = _candidate(db, key, body.get("expected_version"), body["rp_split_preview"], ctx)
    except InvalidFields as error:
        return {"plan": None, "error": error.fields[0]}
    except Conflict:
        return {"plan": None, "error": "version_conflict"}
    return {"plan": plan, "error": None}


def _check_sources(rx, plan, draft):
    ordered = sorted(plan["trace"], key=lambda row: row["line_no"])
    if "copy_row_ids" in draft and draft["copy_row_ids"] != [row["old_line"] for row in ordered]:
        raise InvalidFields(["rp_split.copy_row_ids"])
    carried = _carried(rx, plan)
    if draft.get("paper_origin") != carried["paper_origin"]:
        raise InvalidFields(["rp_split.paper_origin"])
    numbers = {row["old_line"]: row["line_no"] for row in ordered}
    if draft.get("medication_changes", []) != _renumbered_changes(rx, numbers) or draft.get("medication_withdrawals"):
        raise InvalidFields(["rp_split.medication_changes"])
    orders, saved = carried["instructions"], draft.get("instructions", [])
    if saved != orders:
        raise InvalidFields(["rp_split.confirmation" if _checked(saved) != _checked(orders) else "rp_split.instructions"])


def review(db, draft, version, request, ctx, *, onetime):
    """確認と保存の両方で正規化済みの全行を比較し、監査用の対応を返す。"""
    rx, plan, decisions = _candidate(db, draft["prescription_id"], version, request, ctx)
    if onetime != ({"echo": rx["onetime"]} if "onetime" in rx else None):
        raise InvalidFields(["rp_split.onetime"])
    if (any(draft[key] != rx[key] for key in prescriptions.HEADER_FIELDS)
            or any(draft[key] != plan[key] for key in ("lines", "prep_groups", "mixes"))):
        raise InvalidFields(["rp_split.lines"])
    _check_sources(rx, plan, draft)
    recorded = dict(request, prescription_version=version, trace=plan["trace"])
    if decisions:
        recorded["course_decisions"] = decisions
    uses = [row["existing_uses"] for row in plan["adjustments"]]
    draft["digest"] = payload_hash([draft["digest"], "rp_split", ctx.staff_id, recorded, uses])
    return recorded
